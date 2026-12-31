"""Answering a list of moves (8E PR 3): all ticked lines are checked before any file moves."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import Stopped
from test_move_sets import _build, _client, _root, _wanted

from app import main, part_status, run_part
from app.db.models import (
    ActionProposal,
    AssetLink,
    AuditLog,
    MoveSet,
    MoveSetLine,
    Project,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.services import approvals, executor, move_sets
from app.services.executor import SafeExecutionError, settle_pending_moves


async def _project() -> dict[str, str]:
    async with AsyncSessionLocal() as db:
        project = Project(name="Taxes", slug=f"taxes-{uuid.uuid4().hex[:6]}")
        db.add(project)
        await db.commit()
    return {"target_type": "PROJECT", "target_id": str(project.id), "target_name": "Taxes"}


class Listed:
    """Three waiting moves, listed."""

    def __init__(self, folder: Path, built: MoveSet, proposals: list[uuid.UUID]) -> None:
        self.watched, self.built, self.proposals = folder, built, proposals
        self.sources = [folder / f"{n}.txt" for n in ("a", "b", "c")]
        self.dests = [folder / "filed" / p.name for p in self.sources]

    def ids(self, *lines: int) -> list[uuid.UUID]:
        chosen = lines or range(3)
        return [self.built.lines[n].id for n in chosen]


@pytest.fixture
async def listed(tmp_path: Path) -> Listed:
    (tmp_path / "watched").mkdir()
    watched = (tmp_path / "watched").resolve()
    root = await _root(watched)
    target = await _project()
    proposals = [
        await _wanted(root, watched / f"{n}.txt", watched / "filed" / f"{n}.txt", more=target)
        for n in ("a", "b", "c")
    ]
    return Listed(watched, await _build(), proposals)


async def _answer(listed: Listed, ids: list[uuid.UUID] | None = None) -> None:
    async with AsyncSessionLocal() as db:
        await move_sets.take_set(db, listed.built.id, listed.built.fingerprint, ids or listed.ids())
    await move_sets.run_set(listed.built.id)


async def _read(listed: Listed) -> MoveSet:
    async with AsyncSessionLocal() as db:
        return await move_sets.read_move_set(db, listed.built.id)


async def _results(listed: Listed) -> list[str | None]:
    return [line.result for line in (await _read(listed)).lines]


async def _statuses(listed: Listed) -> list[ProposalStatus]:
    async with AsyncSessionLocal() as db:
        return [(await db.get(ActionProposal, p)).status for p in listed.proposals]


async def _entries() -> list[AuditLog]:
    async with AsyncSessionLocal() as db:
        return list((await db.scalars(select(AuditLog).order_by(AuditLog.created_at))).all())


def _nothing_moved(listed: Listed) -> None:
    assert not any(d.exists() and d.read_text() != "in the way" for d in listed.dests)


async def test_every_ticked_line_moves_and_is_filed(listed: Listed) -> None:
    async with _client() as client:
        first = await client.post(
            f"/api/move-sets/{listed.built.id}/decide",
            json={
                "fingerprint": listed.built.fingerprint,
                "line_ids": [str(i) for i in listed.ids(0, 2)],
            },
        )
        after = (await client.get(f"/api/move-sets/{listed.built.id}")).json()

    assert (first.status_code, first.json()["status"]) == (200, "RUNNING")
    assert after["status"] == "DONE"
    assert [(x["ticked"], x["result"]) for x in after["lines"]] == [
        (True, "MOVED"),
        (False, None),
        (True, "MOVED"),
    ]
    assert [d.exists() for d in listed.dests] == [True, False, True]
    assert await _statuses(listed) == [
        ProposalStatus.EXECUTED,
        ProposalStatus.PROPOSED,
        ProposalStatus.EXECUTED,
    ]
    moves = await _entries()
    assert [e.details["move_set"] for e in moves] == [str(listed.built.id)] * 2
    async with AsyncSessionLocal() as db:
        links = (await db.scalars(select(AssetLink))).all()
    assert [x.verified_by_user for x in links] == [True, True]


def _edited(listed: Listed) -> None:
    stat = listed.sources[1].stat()
    listed.sources[1].write_text("B.TXT")  # same size
    os.utime(listed.sources[1], ns=(stat.st_atime_ns, stat.st_mtime_ns))  # and same time


def _taken(listed: Listed) -> None:
    listed.dests[1].parent.mkdir(exist_ok=True)
    listed.dests[1].write_text("in the way")


def _removed(listed: Listed) -> None:
    listed.sources[1].unlink()


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (_edited, move_sets.FILE_CHANGED),
        (_taken, move_sets.EXISTS),
        (_removed, move_sets.FILE_MISSING),
    ],
)
async def test_one_changed_line_means_nothing_moves(listed: Listed, change: Any, why: str) -> None:
    change(listed)

    await _answer(listed)

    result = await _read(listed)
    assert result.status == move_sets.REFUSED and "Nothing was moved" in result.detail
    assert [(x.result, x.detail) for x in result.lines] == [
        (None, None),
        ("CHANGED", why),
        (None, None),
    ]
    _nothing_moved(listed)
    assert await _statuses(listed) == [ProposalStatus.PROPOSED] * 3
    assert await _entries() == []


async def test_a_line_that_is_not_ticked_may_change(listed: Listed) -> None:
    _removed(listed)

    await _answer(listed, listed.ids(0, 2))

    assert (await _read(listed)).status == move_sets.DONE


async def test_a_folder_no_longer_watched_refuses(listed: Listed) -> None:
    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot))
        root.root_path = f"{root.root_path}-elsewhere"  # the folder shown is not watched now
        await db.commit()

    await _answer(listed)

    assert {x.detail for x in (await _read(listed)).lines} == {move_sets.NOT_ALLOWED}
    _nothing_moved(listed)


@pytest.mark.parametrize(
    ("new_name", "why"), [("Old taxes", move_sets.TARGET_CHANGED), (None, move_sets.TARGET_GONE)]
)
async def test_a_target_renamed_or_deleted_refuses(
    listed: Listed, new_name: str | None, why: str
) -> None:
    async with AsyncSessionLocal() as db:
        project = await db.scalar(select(Project))
        if new_name:
            project.name = new_name
        else:
            await db.delete(project)
        await db.commit()

    await _answer(listed)

    assert {x.detail for x in (await _read(listed)).lines} == {why}
    _nothing_moved(listed)


async def test_a_proposal_answered_meanwhile_refuses(listed: Listed) -> None:
    done = await approvals.carry_out_decision(str(listed.proposals[1]), {"approved": False})
    assert done["final_status"] == "REJECTED"

    await _answer(listed)

    assert (await _read(listed)).lines[1].detail == move_sets.ALREADY_ANSWERED
    _nothing_moved(listed)
    assert (await _statuses(listed))[0] == ProposalStatus.PROPOSED


async def test_an_answer_during_the_check_takes_nothing(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = move_sets._check

    async def answered_now(db: Any, lines: Any) -> Any:
        found = await real(db, lines)
        monkeypatch.setattr(move_sets, "_check", real)
        await approvals.carry_out_decision(str(listed.proposals[1]), {"approved": False})
        return found

    monkeypatch.setattr(move_sets, "_check", answered_now)

    await _answer(listed)

    assert (await _read(listed)).status == move_sets.REFUSED
    _nothing_moved(listed)
    assert await _statuses(listed) == [
        ProposalStatus.PROPOSED,
        ProposalStatus.REJECTED,
        ProposalStatus.PROPOSED,
    ]


@pytest.mark.parametrize("bad", ["extra", "marked", "none", "fingerprint"])
async def test_a_wrong_answer_is_refused_whole(listed: Listed, bad: str) -> None:
    ids = listed.ids()
    fingerprint = listed.built.fingerprint
    if bad == "extra":
        ids.append(uuid.uuid4())
    elif bad == "marked":
        async with AsyncSessionLocal() as db:
            (await db.get(MoveSetLine, ids[1])).note = move_sets.EXISTS
            await db.commit()
    elif bad == "none":
        ids = []
    else:
        fingerprint = "0" * 64

    async with AsyncSessionLocal() as db:
        with pytest.raises(move_sets.SetRefused):
            await move_sets.take_set(db, listed.built.id, fingerprint, ids)

    result = await _read(listed)
    assert result.status == move_sets.OPEN and not any(x.ticked for x in result.lines)
    await _answer(listed, listed.ids(0))  # the list can still be answered
    assert (await _read(listed)).status == move_sets.DONE


async def test_a_second_click_is_refused(listed: Listed) -> None:
    body = {"fingerprint": listed.built.fingerprint, "line_ids": [str(i) for i in listed.ids()]}
    async with _client() as client:
        first = await client.post(f"/api/move-sets/{listed.built.id}/decide", json=body)
        second = await client.post(f"/api/move-sets/{listed.built.id}/decide", json=body)

    assert (first.status_code, second.status_code) == (200, 409)
    assert second.json()["detail"] == move_sets.OUT_OF_DATE
    assert len(await _entries()) == 3


async def test_a_single_approval_of_a_taken_line_is_refused(listed: Listed) -> None:
    async with AsyncSessionLocal() as db:
        await move_sets.take_set(db, listed.built.id, listed.built.fingerprint, listed.ids())
    lines = await move_sets._start(listed.built.id)

    assert lines and await _statuses(listed) == [ProposalStatus.APPROVED] * 3
    one = await approvals.carry_out_decision(str(listed.proposals[0]), {"approved": True})
    assert one["final_status"] == "ALREADY_DECIDED"
    _nothing_moved(listed)
    move_sets._running.discard(listed.built.id)


async def test_only_one_list_runs_at_a_time(listed: Listed) -> None:
    move_sets._running.add(uuid.uuid4())
    try:
        async with AsyncSessionLocal() as db:
            with pytest.raises(move_sets.SetRefused, match="still running"):
                await move_sets.take_set(
                    db, listed.built.id, listed.built.fingerprint, listed.ids()
                )
    finally:
        move_sets._running.clear()


def _second_fails(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    real = executor._verified_move
    calls = 0

    def move(src: Path, dest: Path, known: str | None = None) -> tuple[str, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise error
        return real(src, dest, known)

    monkeypatch.setattr(executor, "_verified_move", move)


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (SafeExecutionError("open in another program"), "open in another program"),
        (RuntimeError("x"), "wrong"),
    ],
)
async def test_a_failure_on_the_second_line_stops_there(
    listed: Listed, monkeypatch: pytest.MonkeyPatch, error: Exception, said: str
) -> None:
    _second_fails(monkeypatch, error)

    await _answer(listed)

    result = await _read(listed)
    assert result.status == move_sets.STOPPED and "not started" in result.detail
    assert [x.result for x in result.lines] == ["MOVED", "FAILED", "NOT_STARTED"]
    assert said in result.lines[1].detail
    assert [d.exists() for d in listed.dests] == [True, False, False]
    statuses = await _statuses(listed)
    assert statuses[0] == ProposalStatus.EXECUTED and statuses[2] == ProposalStatus.PROPOSED


async def test_a_closing_app_finishes_the_file_and_stops(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = executor._verified_move

    def move(src: Path, dest: Path, known: str | None = None) -> tuple[str, str]:
        monkeypatch.setattr(part_status, "stop_asked", lambda: True)
        return real(src, dest, known)

    monkeypatch.setattr(executor, "_verified_move", move)

    await _answer(listed)

    result = await _read(listed)
    assert result.status == move_sets.STOPPED and "closing" in result.detail
    assert [x.result for x in result.lines] == ["MOVED", "NOT_STARTED", "NOT_STARTED"]
    assert await _statuses(listed) == [
        ProposalStatus.EXECUTED,
        ProposalStatus.PROPOSED,
        ProposalStatus.PROPOSED,
    ]


def test_stopping_the_api_asks_a_running_list_to_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    class Server:
        started, should_exit = True, False

        def __init__(self, _config: object) -> None:
            servers.append(self)

        def run(self) -> None:
            stops[0]()

    servers: list[Server] = []
    stops: list[Any] = []
    monkeypatch.setattr(part_status._Saying, "stop", False)
    monkeypatch.setattr(part_status, "begin", lambda _: None)
    monkeypatch.setattr(run_part, "refuse_a_copy_that_may_not_run", lambda **_: None)
    monkeypatch.setattr(run_part, "when_input_ends", stops.append)
    monkeypatch.setattr(uvicorn, "Server", Server)

    assert run_part.run_api(1) == 0

    assert part_status.stop_asked() and servers[0].should_exit


def test_a_stop_is_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(part_status._Saying, "stop", False)
    assert not part_status.stop_asked()
    part_status.ask_stop()
    assert part_status.stop_asked()


async def test_a_cut_in_the_middle_is_closed_after_the_next_start(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as cut:
        _second_fails(cut, Stopped())
        with pytest.raises(Stopped):
            await _answer(listed)
    assert await _statuses(listed) == [
        ProposalStatus.EXECUTED,
        ProposalStatus.APPROVED,
        ProposalStatus.APPROVED,
    ]

    assert (await _read(listed)).status == move_sets.RUNNING  # reading closes nothing
    assert await _statuses(listed) == [
        ProposalStatus.EXECUTED,
        ProposalStatus.APPROVED,
        ProposalStatus.APPROVED,
    ]

    async with main.lifespan(main.app):
        pass
    result = await _read(listed)

    assert result.status == move_sets.STOPPED and "closed while" in result.detail
    assert [x.result for x in result.lines] == ["MOVED", "NOT_STARTED", "NOT_STARTED"]
    assert await _statuses(listed) == [
        ProposalStatus.EXECUTED,
        ProposalStatus.PROPOSED,
        ProposalStatus.PROPOSED,
    ]


async def test_an_error_after_the_move_still_says_moved(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = approvals.make_the_link
    calls = 0

    async def fails_once(db: Any, asset: Any, payload: Any) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("after the move")
        return await real(db, asset, payload)

    monkeypatch.setattr(approvals, "make_the_link", fails_once)

    await _answer(listed)

    result = await _read(listed)
    assert result.status == move_sets.DONE
    assert [x.result for x in result.lines] == ["MOVED"] * 3
    assert await _statuses(listed) == [ProposalStatus.EXECUTED] * 3


async def test_a_line_approved_on_its_own_is_not_counted_for_the_list(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as cut:
        _second_fails(cut, Stopped())
        with pytest.raises(Stopped):
            await _answer(listed)
    async with AsyncSessionLocal() as db:
        await settle_pending_moves(db)
    one = await approvals.carry_out_decision(str(listed.proposals[1]), {"approved": True})
    assert one["final_status"] == "EXECUTED"

    async with AsyncSessionLocal() as db:
        await move_sets.close_cut_sets(db)

    assert await _results(listed) == ["MOVED", "NOT_STARTED", "NOT_STARTED"]


async def test_an_unchecked_line_is_looked_at_again_at_a_start(listed: Listed) -> None:
    await _answer(listed, listed.ids(0))
    async with AsyncSessionLocal() as db:
        (await db.get(MoveSetLine, listed.ids()[0])).result = move_sets.UNCHECKED
        await db.commit()
    assert await _results(listed) == ["UNCHECKED", None, None]

    async with AsyncSessionLocal() as db:
        await move_sets.close_cut_sets(db)

    result = await _read(listed)
    assert result.status == move_sets.DONE
    assert [x.result for x in result.lines] == ["MOVED", None, None]


async def test_an_error_between_lines_closes_the_list(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(move_sets, "_record", broken)

    await _answer(listed)

    result = await _read(listed)
    assert result.status == move_sets.STOPPED
    assert [x.result for x in result.lines] == ["MOVED", "NOT_STARTED", "NOT_STARTED"]
    assert await _statuses(listed) == [
        ProposalStatus.EXECUTED,
        ProposalStatus.PROPOSED,
        ProposalStatus.PROPOSED,
    ]
