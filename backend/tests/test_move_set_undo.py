"""Undoing a list of moves (8E PR 4): the last first, file by file."""

# ruff: noqa: F811  (the `listed` fixture is imported, then taken as a parameter)

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_truth import _database  # noqa: F401
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import Stopped
from test_move_set_answer import (
    Listed,
    _answer,
    _entries,
    _read,
    _second_fails,
    listed,  # noqa: F401
)
from test_move_sets import _build, _client

from app import main, part_status
from app.db.models import AssetLink, AuditLog, Category, LinkTargetType, MoveSet
from app.db.session import AsyncSessionLocal
from app.services import executor, move_sets
from app.services.executor import SafeExecutor


async def _undo(listed: Listed) -> None:
    async with AsyncSessionLocal() as db:
        await move_sets.take_undo(db, listed.built.id)
    await move_sets.run_undo(listed.built.id)


async def _undone(listed: Listed) -> list[str | None]:
    return [line.undo_result for line in (await _read(listed)).lines]


def _back(listed: Listed) -> list[bool]:
    return [s.exists() for s in listed.sources]


async def test_every_move_of_a_list_goes_back_the_last_first(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _answer(listed)
    order: list[str] = []
    real = SafeExecutor.rollback_audit_log

    async def noted(db: Any, entry_id: uuid.UUID) -> AuditLog:
        order.append((await db.get(AuditLog, entry_id)).source_path)
        return await real(db, entry_id)

    monkeypatch.setattr(SafeExecutor, "rollback_audit_log", noted)

    async with _client() as client:
        first = await client.post(f"/api/move-sets/{listed.built.id}/undo")
        after = (await client.get(f"/api/move-sets/{listed.built.id}")).json()
        again = await client.post(f"/api/move-sets/{listed.built.id}/undo")

    assert (first.status_code, first.json()["status"]) == (200, "UNDOING")
    assert after["status"] == "UNDONE" and after["detail"] == "3 file(s) went back."
    assert [x["undo_result"] for x in after["lines"]] == ["UNDONE"] * 3
    assert order == [str(p) for p in reversed(listed.sources)]
    assert _back(listed) == [True] * 3 and not any(d.exists() for d in listed.dests)
    async with AsyncSessionLocal() as db:
        assert (await db.scalars(select(AssetLink))).all() == []
    assert (again.status_code, again.json()["detail"]) == (409, move_sets.NOTHING_TO_UNDO)


async def test_a_changed_file_is_left_and_named_and_the_rest_go_back(listed: Listed) -> None:
    await _answer(listed)
    listed.dests[1].write_text("edited since")

    await _undo(listed)

    result = await _read(listed)
    assert await _undone(listed) == ["UNDONE", "LEFT", "UNDONE"]
    assert "changed" in result.lines[1].undo_detail and "1 could not" in result.detail
    assert _back(listed) == [True, False, True] and listed.dests[1].exists()

    listed.dests[1].write_text("b.txt")  # as it was moved
    await _undo(listed)  # the one left can be tried again

    assert await _undone(listed) == ["UNDONE"] * 3
    assert (await _read(listed)).detail == "3 file(s) went back."


async def test_a_move_undone_on_its_own_counts_as_back(listed: Listed) -> None:
    await _answer(listed, listed.ids(0, 1))
    first = next(e for e in await _entries() if e.source_path == str(listed.sources[0]))
    async with AsyncSessionLocal() as db:
        await SafeExecutor.rollback_audit_log(db, first.id)

    await _undo(listed)

    assert await _undone(listed) == ["UNDONE", "UNDONE", None]
    assert _back(listed) == [True] * 3


async def test_a_list_that_moved_nothing_cannot_be_undone(listed: Listed) -> None:
    async with AsyncSessionLocal() as db:
        with pytest.raises(move_sets.SetRefused, match="nothing"):
            await move_sets.take_undo(db, listed.built.id)

    assert (await _read(listed)).status == move_sets.OPEN
    assert move_sets._running == set()


async def test_no_undo_starts_while_a_list_runs(listed: Listed) -> None:
    await _answer(listed)
    move_sets._running.add(uuid.uuid4())
    try:
        async with AsyncSessionLocal() as db:
            with pytest.raises(move_sets.SetRefused, match="still running"):
                await move_sets.take_undo(db, listed.built.id)
    finally:
        move_sets._running.clear()
    assert (await _read(listed)).status == move_sets.DONE


async def test_a_closing_app_stops_between_files(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _answer(listed)
    real = executor._verified_move

    def move(*args: Any) -> Any:
        monkeypatch.setattr(part_status, "stop_asked", lambda: True)
        return real(*args)

    monkeypatch.setattr(executor, "_verified_move", move)

    await _undo(listed)

    assert await _undone(listed) == ["LEFT", "LEFT", "UNDONE"]
    assert _back(listed) == [False, False, True]


async def test_a_cut_undo_is_closed_at_the_next_start(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _answer(listed)
    with monkeypatch.context() as cut:
        _second_fails(cut, Stopped())
        with pytest.raises(Stopped):
            await _undo(listed)
    assert (await _read(listed)).status == move_sets.UNDOING  # reading closes nothing

    async with main.lifespan(main.app):
        pass

    result = await _read(listed)
    assert result.status == move_sets.UNDONE and "2 could not" in result.detail
    assert await _undone(listed) == ["LEFT", "LEFT", "UNDONE"]
    assert result.lines[0].undo_detail == move_sets.CUT_UNDO

    await _undo(listed)

    assert await _undone(listed) == ["UNDONE"] * 3 and _back(listed) == [True] * 3


async def test_an_error_between_files_closes_the_undo(
    listed: Listed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _answer(listed)

    async def broken(*_: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(move_sets, "_record_undo", broken)

    await _undo(listed)

    assert (await _read(listed)).status == move_sets.UNDONE
    assert await _undone(listed) == ["LEFT", "LEFT", "UNDONE"]
    assert move_sets._running == set()


async def test_the_newest_answered_list_is_found_again(listed: Listed) -> None:
    async with _client() as client:
        nothing = (await client.get("/api/move-sets/latest")).json()
        await _answer(listed, listed.ids(0))
        await _build()  # a new, unanswered list does not replace it
        found = (await client.get("/api/move-sets/latest")).json()

    assert nothing is None
    assert (found["id"], found["status"]) == (str(listed.built.id), "DONE")


async def test_a_refused_list_does_not_hide_the_one_to_undo(listed: Listed) -> None:
    await _answer(listed, listed.ids(0))
    again = await _build()
    listed.sources[1].write_text("edited")
    async with AsyncSessionLocal() as db:
        await move_sets.take_set(db, again.id, again.fingerprint, [again.lines[0].id])
    await move_sets.run_set(again.id)

    async with AsyncSessionLocal() as db:
        assert (await db.get(MoveSet, again.id)).status == move_sets.REFUSED
        assert (await move_sets.latest_move_set(db)).id == listed.built.id


async def test_a_private_target_is_marked(listed: Listed) -> None:
    assert [x.target_private for x in listed.built.lines] == [False] * 3
    async with AsyncSessionLocal() as db:
        category = Category(name="Health papers", is_sensitive=True)
        db.add(category)
        await db.commit()
        proposal = await db.get(move_sets.ActionProposal, listed.proposals[0])
        proposal.payload = {
            **proposal.payload,
            "target_type": LinkTargetType.CATEGORY.value,
            "target_id": str(category.id),
        }
        await db.commit()

    again = await _build()

    assert [x.target_private for x in again.lines] == [True, False, False]
