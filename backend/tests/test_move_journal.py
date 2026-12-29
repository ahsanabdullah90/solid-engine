"""A move is written down before the file moves, and settled at start if it was cut off.

Each "stop" ends the run at a file move, as closing the app or losing power would: the session is
never committed. `settle_pending_moves` is what the next start runs.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_truth import (
    _database,  # noqa: F401
    _proposed_move,
)
from test_approval_truth import pytestmark as pytestmark  # needs a database
from test_exact_undo import (
    BOTH_BACK,
    SET_ASIDE,
    Stopped,
    _asset,
    _files,
    _links,
    _move,
    _moved,
    _record,
    _stop_at_move,
    _undo,
)

from app import main
from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetStatus,
    AuditLog,
    LinkTargetType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.services import executor
from app.services.approvals import carry_out_decision
from app.services.executor import (
    MoveConflictPolicy,
    SafeExecutionError,
    SafeExecutor,
    settle_pending_moves,
)
from app.services.hashing import compute_sha256


async def _settle() -> int:
    async with AsyncSessionLocal() as db:
        return await settle_pending_moves(db)


async def _actions() -> list[str]:
    async with AsyncSessionLocal() as db:
        return sorted((await db.scalars(select(AuditLog.action_type))).all())


async def _entry(action: str) -> AuditLog:
    async with AsyncSessionLocal() as db:
        return (await db.scalars(select(AuditLog).where(AuditLog.action_type == action))).one()


async def _new_file(tmp_path: Path) -> tuple[uuid.UUID, Path]:
    """A tracked file that has not been moved yet, and no audit entries."""
    source = tmp_path / "watched" / "in" / "a.txt"
    source.parent.mkdir(parents=True)
    source.write_text("moved", encoding="utf-8")
    (tmp_path / "watched" / "out").mkdir()
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str((tmp_path / "watched").resolve()))
        db.add(root)
        await db.flush()
        asset = Asset(
            root_id=root.id,
            full_path=str(source.resolve()),
            filename="a.txt",
            ext=".txt",
            status=AssetStatus.INDEXED,
        )
        db.add(asset)
        await db.commit()
        return asset.id, source


async def _approve(proposal_id: uuid.UUID) -> None:
    await carry_out_decision(str(proposal_id), {"approved": True})


async def _proposal(proposal_id: uuid.UUID) -> ActionProposal:
    async with AsyncSessionLocal() as db:
        return await db.get(ActionProposal, proposal_id)


async def test_the_entry_is_committed_before_the_file_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, source = await _new_file(tmp_path)
    dest = tmp_path / "watched" / "out" / "a.txt"
    _stop_at_move(monkeypatch, after=False)

    with pytest.raises(Stopped):
        await _move(asset_id, dest)

    entry = await _entry("MOVE_PENDING")
    assert (entry.source_path, entry.dest_path) == (str(source.resolve()), str(dest.resolve()))
    assert entry.sha256_before == compute_sha256(source) and not entry.reversible
    with pytest.raises(SafeExecutionError, match="not reversible"):
        await _undo(entry.id)


@pytest.mark.parametrize("after", [False, True], ids=["before the move", "after the move"])
async def test_a_move_cut_off_is_settled_by_where_the_file_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    asset_id, source = await _new_file(tmp_path)
    dest = tmp_path / "watched" / "out" / "a.txt"
    mend = _stop_at_move(monkeypatch, after=after)
    with pytest.raises(Stopped):
        await _move(asset_id, dest)
    mend()

    assert await _settle() == 0

    place = dest if after else source
    assert Path((await _asset(asset_id)).full_path) == place.resolve()
    assert await _actions() == (["MOVE"] if after else ["MOVE_NOT_DONE"])
    assert place.read_text(encoding="utf-8") == "moved"
    if after:
        await _undo((await _entry("MOVE")).id)
        assert source.exists() and not dest.exists()


async def test_an_approval_cut_off_after_the_move_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    asset_id = (await _proposal(proposal_id)).asset_id
    before = ((await _asset(asset_id)).status, await _links())
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _approve(proposal_id)
    mend()

    assert await _settle() == 0

    assert (await _proposal(proposal_id)).status == ProposalStatus.EXECUTED
    asset = await _asset(asset_id)
    assert Path(asset.full_path).exists() and not source.exists()
    assert asset.status == AssetStatus.LINKED
    assert {kind for kind, _ in await _links()} == {LinkTargetType.PROJECT}
    await _undo((await _entry("MOVE")).id)
    assert source.exists()
    assert ((await _asset(asset_id)).status, await _links()) == before


async def test_an_approval_cut_off_before_the_move_can_be_given_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    mend = _stop_at_move(monkeypatch, after=False)
    with pytest.raises(Stopped):
        await _approve(proposal_id)
    mend()
    assert await _settle() == 0
    assert (await _proposal(proposal_id)).status == ProposalStatus.PROPOSED

    await _approve(proposal_id)

    assert not source.exists()
    assert await _actions() == ["MOVE", "MOVE_NOT_DONE"]


async def test_a_move_the_disk_refuses_is_not_left_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, source = await _new_file(tmp_path)

    def refuse(*_: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(executor.os, "replace", refuse)
    monkeypatch.setattr(executor, "LOCK_RETRY_SECONDS", 0)

    with pytest.raises(SafeExecutionError, match="open in another program"):
        await _move(asset_id, tmp_path / "watched" / "out" / "a.txt")

    assert await _actions() == ["MOVE_NOT_DONE"]
    assert source.exists()


async def _pair_with_records(tmp_path: Path) -> tuple[uuid.UUID, uuid.UUID, Path, Path]:
    """A tracked file and a tracked occupant of the name it is about to take."""
    asset_id, source = await _new_file(tmp_path)
    name = tmp_path / "watched" / "out" / "a.txt"
    name.write_text("was here", encoding="utf-8")
    other = await _record(asset_id, name, status=AssetStatus.INDEXED, sha256=compute_sha256(name))
    return asset_id, other, source, name


async def _stamp_the_move_first() -> None:
    async with AsyncSessionLocal() as db:
        for entry in (await db.scalars(select(AuditLog))).all():
            if "asset_id" in entry.details:
                entry.created_at = datetime(2000, 1, 1, tzinfo=UTC)
        await db.commit()


@pytest.mark.parametrize(
    ("number", "after"),
    [(1, False), (1, True), (2, True)],
    ids=["before either move", "between the two", "after both"],
)
@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_a_pair_cut_off_is_settled_one_file_at_a_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy: MoveConflictPolicy,
    number: int,
    after: bool,
) -> None:
    asset_id, other, source, name = await _pair_with_records(tmp_path)
    mend = _stop_at_move(monkeypatch, number, after=after)
    with pytest.raises(Stopped):
        await _move(asset_id, name, conflict_policy=policy)
    mend()
    await _stamp_the_move_first()  # Windows can give both entries the same time

    assert await _settle() == 0

    mine = Path((await _asset(asset_id)).full_path)
    theirs = Path((await _asset(other)).full_path)
    assert mine.read_text(encoding="utf-8") == "moved"
    assert theirs.read_text(encoding="utf-8") == "was here"
    assert (mine == name.resolve()) == (number == 2)
    assert (theirs != name.resolve()) == after
    assert not [a for a in await _actions() if a.endswith("_PENDING")]
    if after:  # what did happen can be undone, the set-aside file on its own if need be
        async with AsyncSessionLocal() as db:
            stmt = select(AuditLog).where(AuditLog.reversible.is_(True))
            done = (await db.scalars(stmt)).all()
        await _undo(done[0].id)
        assert _files(tmp_path) == {"watched/in/a.txt": "moved", "watched/out/a.txt": "was here"}
        assert Path((await _asset(asset_id)).full_path) == source.resolve()
        assert Path((await _asset(other)).full_path) == name.resolve()


@pytest.mark.parametrize("after", [False, True], ids=["before the move", "after the move"])
async def test_a_quarantine_cut_off_is_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    asset_id, source = await _new_file(tmp_path)
    mend = _stop_at_move(monkeypatch, after=after)
    with pytest.raises(Stopped):
        async with AsyncSessionLocal() as db:
            await SafeExecutor.quarantine_asset(db, await db.get(Asset, asset_id))
    mend()

    assert await _settle() == 0

    asset = await _asset(asset_id)
    assert Path(asset.full_path).read_text(encoding="utf-8") == "moved"
    assert asset.status == (AssetStatus.QUARANTINED if after else AssetStatus.INDEXED)
    assert (asset.quarantined_at is not None) == after
    assert await _actions() == (["QUARANTINE"] if after else ["QUARANTINE_NOT_DONE"])
    if after:
        await _undo((await _entry("QUARANTINE")).id)
        assert source.exists()


@pytest.mark.parametrize("after", [False, True], ids=["before the move", "after the move"])
async def test_an_undo_cut_off_is_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: bool
) -> None:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    mend = _stop_at_move(monkeypatch, after=after)
    with pytest.raises(Stopped):
        await _undo(audit_id)
    mend()
    assert await _actions() == ["MOVE", "ROLLBACK_PENDING"]

    assert await _settle() == 0

    place = source if after else dest
    assert Path((await _asset(asset_id)).full_path) == place.resolve()
    assert await _actions() == ["MOVE", "ROLLBACK" if after else "ROLLBACK_NOT_DONE"]
    if after:
        with pytest.raises(SafeExecutionError, match="already been reverted"):
            await _undo(audit_id)
    else:
        await _undo(audit_id)
        assert source.exists()


async def test_an_undo_of_a_pair_cut_between_its_halves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, other, _, name = await _pair_with_records(tmp_path)
    log = await _move(asset_id, name, conflict_policy=MoveConflictPolicy.RENAME_EXISTING)
    mend = _stop_at_move(monkeypatch, 2, after=False)
    with pytest.raises(Stopped):
        await _undo(log.id)
    mend()

    assert await _settle() == 0

    assert await _actions() == ["MOVE", "MOVE", "ROLLBACK", "ROLLBACK_NOT_DONE"]
    await _undo(uuid.UUID(log.details["displaced_audit_id"]))
    assert _files(tmp_path) == BOTH_BACK
    assert Path((await _asset(other)).full_path) == name.resolve()


async def test_an_undo_finished_by_a_second_try_leaves_nothing_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_id, _, _, _ = await _moved(tmp_path)
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _undo(audit_id)
    mend()
    await _undo(audit_id)

    assert await _settle() == 0

    assert await _actions() == ["MOVE", "ROLLBACK", "ROLLBACK_NOT_DONE"]


async def test_a_file_in_neither_place_stays_pending_until_it_is_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, source = await _new_file(tmp_path)
    dest = tmp_path / "watched" / "out" / "a.txt"
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _move(asset_id, dest)
    mend()
    (tmp_path / "watched").rename(tmp_path / "unplugged")

    assert await _settle() == 1

    assert await _actions() == ["MOVE_PENDING"]
    assert Path((await _asset(asset_id)).full_path) == source.resolve()
    (tmp_path / "unplugged").rename(tmp_path / "watched")
    assert await _settle() == 0
    assert Path((await _asset(asset_id)).full_path) == dest.resolve()


async def test_a_file_in_both_places_is_left_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, source = await _new_file(tmp_path)
    dest = tmp_path / "watched" / "out" / "a.txt"
    mend = _stop_at_move(monkeypatch, after=False)
    with pytest.raises(Stopped):
        await _move(asset_id, dest)
    mend()
    dest.write_bytes(source.read_bytes())  # a copy to another drive, cut before the removal

    assert await _settle() == 0

    assert source.exists() and dest.exists()
    assert Path((await _asset(asset_id)).full_path) == source.resolve()
    assert "also at" in (await _entry("MOVE_NOT_DONE")).details["not_done"]


async def test_starting_the_app_settles_what_was_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[bool] = []

    async def settle(db: object) -> int:
        asked.append(True)
        return 0

    monkeypatch.setattr(main, "settle_pending_moves", settle)
    async with main.lifespan(main.app):
        pass

    assert asked == [True]


async def _cut_move(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, after: bool) -> tuple:
    asset_id, source = await _new_file(tmp_path)
    dest = tmp_path / "watched" / "out" / "a.txt"
    mend = _stop_at_move(monkeypatch, after=after)
    with pytest.raises(Stopped):
        await _move(asset_id, dest)
    mend()
    return asset_id, source, dest


async def _change(asset_id: uuid.UUID, **values: Any) -> None:
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        for key, value in values.items():
            setattr(asset, key, value)
        await db.commit()


async def test_a_file_edited_after_a_move_that_never_happened_closes_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, source, _ = await _cut_move(tmp_path, monkeypatch, after=False)
    source.write_text("edited since", encoding="utf-8")

    assert await _settle() == 0

    assert await _actions() == ["MOVE_NOT_DONE"]


async def test_a_record_that_has_moved_on_is_not_pulled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _, _ = await _cut_move(tmp_path, monkeypatch, after=True)
    elsewhere = str(tmp_path / "watched" / "later" / "a.txt")
    await _change(asset_id, full_path=elsewhere)  # a scan has seen the file there since

    assert await _settle() == 0

    assert (await _asset(asset_id)).full_path == elsewhere
    assert await _actions() == ["MOVE"]


async def test_a_record_a_scan_marked_missing_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _, dest = await _cut_move(tmp_path, monkeypatch, after=True)
    await _change(asset_id, status=AssetStatus.MISSING, missing_since=datetime.now(UTC))

    assert await _settle() == 0

    asset = await _asset(asset_id)
    assert (asset.status, asset.missing_since) == (AssetStatus.INDEXED, None)
    assert Path(asset.full_path) == dest.resolve()


@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_an_undo_of_a_pair_cut_after_both_is_settled_moved_file_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: MoveConflictPolicy
) -> None:
    asset_id, other, source, name = await _pair_with_records(tmp_path)
    log = await _move(asset_id, name, conflict_policy=policy)
    mend = _stop_at_move(monkeypatch, 2, after=True)
    with pytest.raises(Stopped):
        await _undo(log.id)
    mend()
    async with AsyncSessionLocal() as db:  # the file set aside looks older: the order must hold
        pending = select(AuditLog).where(AuditLog.action_type == "ROLLBACK_PENDING")
        for entry in (await db.scalars(pending)).all():
            year = 2001 if entry.details.get("asset_id") else 2000
            entry.created_at = datetime(year, 1, 1, tzinfo=UTC)
        await db.commit()

    assert await _settle() == 0

    mine, theirs = await _asset(asset_id), await _asset(other)
    assert (Path(mine.full_path), mine.status) == (source.resolve(), AssetStatus.INDEXED)
    assert (Path(theirs.full_path), theirs.status) == (name.resolve(), AssetStatus.INDEXED)
    assert not [a for a in await _actions() if a.endswith("_PENDING")]


async def test_an_undo_whose_record_has_moved_on_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_id, source, _, asset_id = await _moved(tmp_path)
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _undo(audit_id)
    mend()
    elsewhere = str(tmp_path / "watched" / "later" / "a.txt")
    await _change(asset_id, full_path=elsewhere)  # a scan has seen the file there since

    assert await _settle() == 0

    assert (await _asset(asset_id)).full_path == elsewhere and source.exists()
    assert await _actions() == ["MOVE", "ROLLBACK"]
    with pytest.raises(SafeExecutionError, match="already been reverted"):
        await _undo(audit_id)


async def test_a_move_reads_the_file_only_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _ = await _new_file(tmp_path)
    read: list[str] = []

    def count(path: str | Path) -> str | None:
        read.append(Path(path).parent.name)
        return compute_sha256(path)

    monkeypatch.setattr(executor, "compute_sha256", count)

    await _move(asset_id, tmp_path / "watched" / "out" / "a.txt")

    assert read == ["in", "out"]  # once before, once after


# Moves a file and is ended the moment it has moved, as Windows ends what a shutdown cuts off.
ENDED_IN_A_MOVE = """
import asyncio, os, sys, uuid
from app.db.models import Asset
from app.db.session import AsyncSessionLocal
from app.event_loop import new_event_loop
from app.services import executor

real = executor._verified_move

def moved_and_ended(*args):
    real(*args)
    os._exit(7)

executor._verified_move = moved_and_ended

async def move():
    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(sys.argv[1]))
        await executor.SafeExecutor.move_asset(db, asset, sys.argv[2])

with asyncio.Runner(loop_factory=new_event_loop) as runner:
    runner.run(move())
"""


async def test_a_move_cut_off_by_the_end_of_the_app_is_settled_at_the_next_start(
    tmp_path: Path,
) -> None:
    asset_id, source = await _new_file(tmp_path)
    dest = tmp_path / "watched" / "out" / "a.txt"

    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", ENDED_IN_A_MOVE, str(asset_id), str(dest)],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "DATABASE_URL": settings.database_url},
        check=False,
        timeout=120,
    )
    assert done.returncode == 7 and dest.exists() and not source.exists()
    assert await _actions() == ["MOVE_PENDING"]

    async with main.lifespan(main.app):
        pass

    assert await _actions() == ["MOVE"]
    assert Path((await _asset(asset_id)).full_path) == dest.resolve()
