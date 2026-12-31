"""The same checks for every way to decide: the folder, one answer, one card per file."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from test_approval_truth import (
    _database,  # noqa: F401 - the database fixture
    _proposed_move,
)
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_contract_inbox import _call

from app.api import routes_proposals
from app.db.models import (
    ActionProposal,
    Asset,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.modules.sorting import nodes
from app.paths import DATA_HOME
from app.services import approvals, job_queue
from app.workers import arq_worker


async def _status(proposal_id: uuid.UUID) -> ProposalStatus:
    async with AsyncSessionLocal() as db:
        return (await db.get(ActionProposal, proposal_id)).status


async def test_a_project_folder_is_never_a_protected_place(tmp_path: Path) -> None:
    for folder in (str(DATA_HOME), str(tmp_path / ".solid_vault")):
        made = await _call(
            "POST", "/api/projects", json={"name": "Bad", "canonical_folder": folder}
        )
        assert made.status_code == 422, folder

    # One made before this was checked is left out when a file is to be moved.
    good = str(tmp_path / "Alpha")
    async with AsyncSessionLocal() as db:
        db.add(Project(name="Old", slug="old", canonical_folder=str(DATA_HOME)))
        db.add(Project(name="Alpha", slug="alpha", canonical_folder=good))
        await db.commit()
        allowed = await approvals.allowed_move_roots(db)
    assert good in allowed
    assert str(DATA_HOME) not in allowed

    # The project page says why, and the saved folder is left as it is.
    listed = {p["name"]: p for p in (await _call("GET", "/api/projects")).json()}
    assert listed["Alpha"]["folder_problem"] is None
    assert "app" in listed["Old"]["folder_problem"]
    assert listed["Old"]["canonical_folder"] == str(DATA_HOME)


async def test_a_suggested_folder_is_checked_when_the_answer_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        for root in (await db.scalars(select(WatchedRoot))).all():
            root.root_path = str(tmp_path / "elsewhere")  # no longer watched since the card
        for project in (await db.scalars(select(Project))).all():
            project.canonical_folder = None
        await db.commit()

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})
    assert decided.json()["result"] == "DESTINATION_REFUSED"
    result = await approvals.carry_out_decision(str(proposal_id), {"approved": True})

    assert result["final_status"] == "DESTINATION_REFUSED"
    assert source.exists()
    assert await _status(proposal_id) == ProposalStatus.PROPOSED


async def test_a_move_can_be_approved_while_everything_is_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        for root in (await db.scalars(select(WatchedRoot))).all():
            root.enabled = False
        await db.commit()

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})

    assert decided.json()["result"] == "EXECUTED"
    assert not source.exists()


async def test_a_folder_paused_as_unsafe_takes_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)

    async def protected(_db: object) -> list[Path]:
        return [tmp_path]  # the watched folder now holds a protected place

    monkeypatch.setattr(approvals, "protected_places", protected)
    async with AsyncSessionLocal() as db:
        for root in (await db.scalars(select(WatchedRoot))).all():
            root.enabled = False
        await db.commit()

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})

    assert decided.json()["result"] == "DESTINATION_REFUSED"
    assert source.exists()


@pytest.mark.parametrize("mark", [None, "{}"])
async def test_a_folder_not_recognised_takes_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mark: str | None
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    marker = tmp_path / "watched" / ".solid_root"
    if mark is None:
        marker.unlink()  # as after loading another computer's database
    else:
        marker.write_text(mark, encoding="utf-8")

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})

    assert decided.json()["result"] == "DESTINATION_REFUSED"
    assert source.exists()


async def test_a_folder_replaced_by_a_link_takes_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    shown = tmp_path / "watched" / "project"
    other = tmp_path / "watched" / "other"
    other.mkdir()
    shown.rmdir()
    shown.symlink_to(other, target_is_directory=True)

    decided = await _call("POST", f"/api/proposals/{proposal_id}/decide", json={"approved": True})

    assert decided.json()["result"] == "DESTINATION_REFUSED"
    assert source.exists() and not list(other.iterdir())


async def test_a_no_wins_over_a_yes_given_at_the_same_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, *_ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        (await db.get(ActionProposal, proposal_id)).action_type = ProposalActionType.CLOUD_SEND
        root = (await db.scalars(select(WatchedRoot))).first()
        root.local_only = False
        await db.commit()

    async with AsyncSessionLocal() as first, AsyncSessionLocal() as second:
        yes = await first.get(ActionProposal, proposal_id)
        no = await second.get(ActionProposal, proposal_id)  # both saw it waiting
        monkeypatch.setattr(job_queue, "enqueue", _no_queue)
        assert await routes_proposals._decide_cloud_send(first, yes, True, False) is None
        assert await routes_proposals._decide_cloud_send(second, no, False, False) is None
        assert await routes_proposals._decide_cloud_send(first, yes, True, False)  # too late

    assert await _status(proposal_id) == ProposalStatus.REJECTED


async def _no_queue(*args: object, **kwargs: object) -> str:
    return "queued"


async def test_two_sorts_at_once_leave_one_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, *_ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        asset_id = (await db.get(ActionProposal, proposal_id)).asset_id

    async def sort() -> None:
        async with AsyncSessionLocal() as db:
            asset = await db.get(Asset, asset_id)
            await nodes._create_proposal(
                db, {"asset_id": str(asset_id)}, asset, ProposalActionType.LINK, {}, "made up"
            )

    await asyncio.gather(*(sort() for _ in range(4)))

    async with AsyncSessionLocal() as db:
        open_cards = (
            await db.scalars(
                select(ActionProposal.id).where(
                    ActionProposal.asset_id == asset_id,
                    ActionProposal.status == ProposalStatus.PROPOSED,
                )
            )
        ).all()
    assert len(open_cards) == 1


class _Queue:
    def __init__(self, waiting: set[str]) -> None:
        self.waiting = waiting

    async def enqueue_job(self, job: str, asset_id: str, **options: object) -> object:
        self.waiting.add(asset_id)
        return object()

    async def aclose(self) -> None:
        return None


async def test_sort_again_twice_says_it_is_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nothing_in_the_queue: set[str]
) -> None:
    proposal_id, *_ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        (await db.get(ActionProposal, proposal_id)).status = ProposalStatus.EXPIRED
        await db.commit()

    async def connect() -> _Queue:
        return _Queue(nothing_in_the_queue)

    monkeypatch.setattr(job_queue, "connect", connect)
    first = await _call("POST", f"/api/proposals/{proposal_id}/sort-again")
    second = await _call("POST", f"/api/proposals/{proposal_id}/sort-again")

    assert first.status_code == 200
    assert second.status_code == 409
    assert "already waiting" in second.json()["detail"]


async def test_sorts_waiting_out_a_pause_share_one_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, *_ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        asset_id = str((await db.get(ActionProposal, proposal_id)).asset_id)
    names: list[str] = []

    class Redis:
        async def enqueue_job(self, job: str, *args: str, **options: object) -> None:
            names.append(str(options["_job_id"]))

    class Paused:
        paused = True

    async def wanted(_asset_id: str) -> tuple[None, bool]:
        return None, False

    async def paused(_db: object) -> Paused:
        return Paused()

    monkeypatch.setattr(arq_worker, "_sort_no_longer_wanted", wanted)
    monkeypatch.setattr(arq_worker, "load_settings", paused)
    monkeypatch.setattr(arq_worker.time, "time", lambda: 1_000_000.0)
    for _ in range(2):
        await arq_worker.classify_asset_job({"redis": Redis()}, asset_id)

    assert names == [f"sort-paused:{asset_id}:1000200"] * 2
