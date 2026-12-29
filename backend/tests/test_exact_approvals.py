"""An approval carries out exactly what was shown, once (8E PR 1)."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select
from test_approval_truth import (
    _database,  # noqa: F401 - the database fixture
    _decide,
    _proposed_move,
)
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    ProposalActionType,
    ProposalStatus,
)
from app.db.session import AsyncSessionLocal
from app.modules.sorting import nodes, workflow
from app.services import approvals, executor
from app.services.executor import SafeExecutor, settle_pending_moves


class Stopped(BaseException):
    """The app closing in the middle of an approval."""


async def _proposal(proposal_id: uuid.UUID) -> ActionProposal:
    async with AsyncSessionLocal() as db:
        return await db.get(ActionProposal, proposal_id)


async def _moves(proposal_id: uuid.UUID) -> list[AuditLog]:
    async with AsyncSessionLocal() as db:
        stmt = select(AuditLog).where(AuditLog.proposal_id == proposal_id)
        return list((await db.scalars(stmt)).all())


async def _restart() -> None:
    async with AsyncSessionLocal() as db:
        await settle_pending_moves(db)


def _stop_after_the_move(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stop(*args: object, **kwargs: object) -> bool:
        raise Stopped

    monkeypatch.setattr(approvals, "make_the_link", stop)


def _stop_before_the_move(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stop(*args: object, **kwargs: object) -> None:
        raise Stopped

    monkeypatch.setattr(approvals, "_link_it_will_add", stop)


async def _approve(proposal_id: uuid.UUID, approved: bool = True) -> str:
    result = await approvals.carry_out_decision(str(proposal_id), {"approved": approved})
    return result["final_status"]


async def test_two_answers_at_once_move_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, _, _ = await _proposed_move(tmp_path, monkeypatch)

    results = await asyncio.gather(_approve(proposal_id), _approve(proposal_id))

    assert sorted(results) == ["ALREADY_DECIDED", "EXECUTED"]
    assert (await _proposal(proposal_id)).status == ProposalStatus.EXECUTED
    assert [e.action_type for e in await _moves(proposal_id)] == ["MOVE"]


@pytest.mark.parametrize("first", [True, False])
async def test_the_first_answer_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: bool
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    await _approve(proposal_id, first)

    assert await _approve(proposal_id, not first) == "ALREADY_DECIDED"

    wanted = ProposalStatus.EXECUTED if first else ProposalStatus.REJECTED
    assert (await _proposal(proposal_id)).status == wanted
    assert source.exists() is not first


async def test_a_name_taken_since_refuses_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    dest = Path((await _proposal(proposal_id)).payload["destination_path"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("another file that came later")

    assert await _approve(proposal_id) == "MOVE_FAILED"

    assert source.exists() and dest.read_text() == "another file that came later"
    assert sorted(p.name for p in dest.parent.iterdir()) == [dest.name]
    failed = await _proposal(proposal_id)
    assert failed.status == ProposalStatus.FAILED
    assert "already in that folder" in failed.payload["failed_reason"]
    assert await _moves(proposal_id) == []


async def test_a_file_edited_between_the_check_and_the_move_is_not_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)

    async def edited_now(*args: object) -> None:
        source.write_text("saved again while the answer was carried out")

    monkeypatch.setattr(approvals, "_link_it_will_add", edited_now)

    assert await _approve(proposal_id) == "MOVE_FAILED"

    assert source.exists()
    assert "changed after you were asked" in (await _proposal(proposal_id)).payload["failed_reason"]
    assert await _moves(proposal_id) == []


async def test_other_moves_still_take_a_free_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, watched, _ = await _proposed_move(tmp_path, monkeypatch)
    asset_id = (await _proposal(proposal_id)).asset_id
    taken = watched / "taken.pdf"
    taken.write_text("there first")

    async with AsyncSessionLocal() as db:
        await SafeExecutor.move_asset(db, await db.get(Asset, asset_id), taken)

    assert (watched / "taken_1.pdf").exists() and taken.read_text() == "there first"


async def test_a_proposal_shows_a_name_that_is_free(tmp_path: Path) -> None:
    folder = tmp_path / "Project"
    folder.mkdir()
    (folder / "bill.pdf").write_text("an older bill")
    asset = Asset(filename="bill.pdf", full_path=str(tmp_path / "bill.pdf"))
    assert nodes._shown_destination(folder, asset) == str(folder / "bill_1.pdf")
    already_there = Asset(filename="bill.pdf", full_path=str(folder / "bill.pdf"))
    assert nodes._shown_destination(folder, already_there) == str(folder / "bill.pdf")


async def test_cut_before_the_move_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    with monkeypatch.context() as cut:
        _stop_before_the_move(cut)
        with pytest.raises(Stopped):
            await _approve(proposal_id)
    assert (await _proposal(proposal_id)).status == ProposalStatus.APPROVED

    await _restart()

    assert source.exists()
    again = await _proposal(proposal_id)
    assert again.status == ProposalStatus.PROPOSED and again.decided_at is None


async def test_cut_after_the_move_is_finished_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    asset_id = (await _proposal(proposal_id)).asset_id
    with monkeypatch.context() as cut:
        _stop_after_the_move(cut)
        with pytest.raises(Stopped):
            await _approve(proposal_id)
    assert not source.exists()

    await _restart()

    assert (await _proposal(proposal_id)).status == ProposalStatus.EXECUTED
    async with AsyncSessionLocal() as db:
        assert (await db.get(Asset, asset_id)).status == AssetStatus.LINKED
        links = (await db.scalars(select(AssetLink).where(AssetLink.asset_id == asset_id))).all()
    assert [link.verified_by_user for link in links] == [True]


async def test_an_error_after_the_move_still_finishes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, _, _ = await _proposed_move(tmp_path, monkeypatch)

    async def broken(*args: object) -> bool:
        raise RuntimeError("the database went away for a moment")

    monkeypatch.setattr(approvals, "make_the_link", broken)

    with pytest.raises(RuntimeError):
        await _approve(proposal_id)

    assert (await _proposal(proposal_id)).status == ProposalStatus.EXECUTED


async def test_an_error_before_the_move_asks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)

    async def broken(*args: object) -> None:
        raise RuntimeError("something unexpected")

    monkeypatch.setattr(approvals, "_link_it_will_add", broken)

    with pytest.raises(RuntimeError):
        await _approve(proposal_id)

    assert source.exists()
    assert (await _proposal(proposal_id)).status == ProposalStatus.PROPOSED


async def test_an_approved_cloud_send_is_left_alone_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, _, _ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        proposal = await db.get(ActionProposal, proposal_id)
        proposal.action_type = ProposalActionType.CLOUD_SEND
        proposal.status = ProposalStatus.APPROVED
        await db.commit()

    await _restart()

    assert (await _proposal(proposal_id)).status == ProposalStatus.APPROVED


async def _thread(proposal_id: uuid.UUID) -> str:
    return (await _proposal(proposal_id)).langgraph_thread_id


@pytest.mark.parametrize("second", [True, False])
async def test_after_a_cut_the_second_answer_is_the_one_carried_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: bool
) -> None:
    """With the real workflow: the first answer is still written in the paused thread."""
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    thread = await _thread(proposal_id)
    with monkeypatch.context() as cut:
        _stop_before_the_move(cut)
        with pytest.raises(Stopped):
            await workflow.resume_file_workflow(thread, {"approved": True})
    await _restart()

    result = await workflow.resume_file_workflow(thread, {"approved": second})

    assert result["final_status"] == ("EXECUTED" if second else "REJECTED")
    assert source.exists() is not second
    assert len(await _moves(proposal_id)) == int(second)


async def test_a_cut_while_the_answer_is_saved_does_not_keep_the_old_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopped after the pause took the answer and before the workflow saved that step: a plain
    resume would then carry out the old answer."""
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    thread = await _thread(proposal_id)

    async def stops(*args: object, **kwargs: object) -> None:
        raise Stopped

    with monkeypatch.context() as cut:
        cut.setattr(AsyncPostgresSaver, "aput", stops)
        with pytest.raises(Stopped):
            await workflow.resume_file_workflow(thread, {"approved": True})
    assert source.exists()

    result = await workflow.resume_file_workflow(thread, {"approved": False})

    assert result["final_status"] == "REJECTED"
    assert source.exists()
    assert (await _proposal(proposal_id)).status == ProposalStatus.REJECTED


async def test_a_move_that_cannot_be_checked_yet_stays_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cut after the file left and before that was recorded, and now it is in neither place (a
    drive that is not connected): do not ask again."""
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    real = executor._verified_move

    def move_then_stop(src: Path, dest: Path, known: str | None = None) -> None:
        real(src, dest, known)
        raise Stopped

    with monkeypatch.context() as cut:
        cut.setattr(executor, "_verified_move", move_then_stop)
        with pytest.raises(Stopped):
            await _approve(proposal_id)
    dest = Path((await _proposal(proposal_id)).payload["destination_path"])
    away = dest.rename(tmp_path / "away.txt")

    await _restart()
    assert (await _proposal(proposal_id)).status == ProposalStatus.APPROVED

    away.rename(dest)
    await _restart()
    assert (await _proposal(proposal_id)).status == ProposalStatus.EXECUTED
    assert not source.exists()


async def test_a_taken_name_keeps_the_proposal_and_takes_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    shown = Path((await _proposal(proposal_id)).payload["destination_path"])
    shown.parent.mkdir(parents=True, exist_ok=True)
    shown.write_text("came later")
    other = shown.with_name("other.txt")

    assert (await _decide(proposal_id))["result"] == "NAME_TAKEN"
    assert (await _decide(proposal_id, shown))["result"] == "NAME_TAKEN"
    assert (await _proposal(proposal_id)).status == ProposalStatus.PROPOSED and source.exists()

    assert (await _decide(proposal_id, other))["result"] == "EXECUTED"
    assert other.exists() and shown.read_text() == "came later"


async def test_a_move_that_fails_its_check_stays_taken_until_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    proposal = await _proposal(proposal_id)
    dest = Path(proposal.payload["destination_path"])
    real = executor.compute_sha256

    def wrong_once(path: Path) -> str:
        if path == dest and not source.exists():
            monkeypatch.setattr(executor, "compute_sha256", real)
            return "0" * 64
        return real(path)

    monkeypatch.setattr(executor, "compute_sha256", wrong_once)

    with pytest.raises(HTTPException) as refused:
        await _decide(proposal_id)

    assert refused.value.status_code == 409
    assert "checked at the next start" in refused.value.detail
    assert (await _proposal(proposal_id)).status == ProposalStatus.APPROVED

    await _restart()

    assert (await _proposal(proposal_id)).status == ProposalStatus.EXECUTED
    async with AsyncSessionLocal() as db:
        links = (
            await db.scalars(select(AssetLink).where(AssetLink.asset_id == proposal.asset_id))
        ).all()
    assert [link.verified_by_user for link in links] == [True]
    assert dest.exists() and not source.exists()
