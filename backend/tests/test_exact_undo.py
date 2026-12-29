"""Undo puts a moved file back exactly, or refuses and says why.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_approval_truth import (
    _database,  # noqa: F401
    _decide,
    _proposed_move,
)
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.config import settings
from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    LinkSource,
    LinkTargetType,
    WatchedRoot,
)
from app.db.session import AsyncSessionLocal
from app.services import executor
from app.services.executor import MoveConflictPolicy, SafeExecutionError, SafeExecutor
from app.services.hashing import compute_fast_hash, compute_sha256
from app.watcher.reconciler import upsert_single_file

SET_ASIDE = [MoveConflictPolicy.RENAME_EXISTING, MoveConflictPolicy.QUARANTINE_EXISTING]


async def _moved(
    tmp_path: Path,
    *,
    to: str = "watched/out/a.txt",
    occupant: str | None = None,
    policy: MoveConflictPolicy = MoveConflictPolicy.RENAME_NEW,
) -> tuple[uuid.UUID, Path, Path, uuid.UUID]:
    """(audit entry, old place, new place, asset) of one file moved by the app."""
    source = tmp_path / "watched" / "in" / "a.txt"
    source.parent.mkdir(parents=True)
    source.write_text("moved", encoding="utf-8")
    dest = tmp_path / to
    if occupant is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(occupant, encoding="utf-8")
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
        log = await SafeExecutor.move_asset(db, asset, dest, conflict_policy=policy)
        assert log is not None
        return log.id, source, dest, asset.id


async def _undo(audit_id: uuid.UUID) -> AuditLog:
    async with AsyncSessionLocal() as db:
        return await SafeExecutor.rollback_audit_log(db, audit_id)


async def _asset(asset_id: uuid.UUID) -> Asset:
    async with AsyncSessionLocal() as db:
        return await db.get(Asset, asset_id)


async def _entries(action: str) -> list[AuditLog]:
    async with AsyncSessionLocal() as db:
        stmt = select(AuditLog).where(AuditLog.action_type == action).order_by(AuditLog.created_at)
        return list((await db.scalars(stmt)).all())


async def _links() -> set[tuple[LinkTargetType, uuid.UUID]]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(select(AssetLink))
        return {(link.target_type, link.target_id) for link in rows}


async def _refused(audit_id: uuid.UUID, why: str) -> None:
    with pytest.raises(SafeExecutionError, match=why):
        await _undo(audit_id)
    assert await _entries("ROLLBACK") == []


async def _approved_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[uuid.UUID, Path, uuid.UUID, tuple[AssetStatus, set]]:
    """A suggested move, approved. Also how the file stood before the approval."""
    proposal_id, source, _, _ = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset))
    before = (asset.status, await _links())
    assert (await _decide(proposal_id))["result"] == "EXECUTED"
    (moved,) = await _entries("MOVE")
    assert not source.exists()
    return moved.id, source, asset.id, before


@pytest.mark.parametrize("mode", ["manual", "auto"])
async def test_status_and_links_come_back_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(settings, "approval_mode", mode)
    audit_id, source, asset_id, before = await _approved_move(tmp_path, monkeypatch)
    assert (await _asset(asset_id)).status == AssetStatus.LINKED
    assert len(await _links()) == 1  # manual: made by the approval; auto: there before it
    assert bool(before[1]) == (mode == "auto")

    await _undo(audit_id)

    asset = await _asset(asset_id)
    assert source.read_text(encoding="utf-8") == "Renovation plan"
    assert Path(asset.full_path) == source.resolve() and asset.filename == "plan.txt"
    assert (asset.status, await _links()) == before


async def test_a_file_filed_by_hand_since_stays_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "approval_mode", "manual")
    audit_id, _, asset_id, _ = await _approved_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        category = Category(name="Receipts")
        db.add(category)
        await db.flush()
        db.add(
            AssetLink(
                asset_id=asset_id,
                target_type=LinkTargetType.CATEGORY,
                target_id=category.id,
                source=LinkSource.USER,
            )
        )
        await db.commit()
        kept = (LinkTargetType.CATEGORY, category.id)

    await _undo(audit_id)

    assert await _links() == {kept}
    assert (await _asset(asset_id)).status == AssetStatus.LINKED


async def test_the_old_name_taken_meanwhile_is_refused(tmp_path: Path) -> None:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    source.write_text("newcomer", encoding="utf-8")

    await _refused(audit_id, "another file is now at")

    assert source.read_text(encoding="utf-8") == "newcomer"
    assert dest.read_text(encoding="utf-8") == "moved"
    assert Path((await _asset(asset_id)).full_path) == dest.resolve()

    source.rename(source.with_name("newcomer.txt"))  # and once it is out of the way
    await _undo(audit_id)
    assert source.read_text(encoding="utf-8") == "moved" and not dest.exists()
    assert sorted(p.name for p in source.parent.iterdir()) == ["a.txt", "newcomer.txt"]


async def test_a_file_changed_at_its_new_place_is_refused(tmp_path: Path) -> None:
    audit_id, source, dest, _ = await _moved(tmp_path)
    dest.write_text("edited since", encoding="utf-8")

    await _refused(audit_id, "File changed")

    assert dest.read_text(encoding="utf-8") == "edited since" and not source.exists()


async def test_a_missing_old_folder_is_made_again(tmp_path: Path) -> None:
    audit_id, source, dest, _ = await _moved(tmp_path)
    source.parent.rmdir()

    await _undo(audit_id)

    assert source.read_text(encoding="utf-8") == "moved" and not dest.exists()


async def test_a_missing_watched_folder_is_not_made_again(tmp_path: Path) -> None:
    audit_id, source, dest, _ = await _moved(tmp_path, to="projects/a.txt")
    (tmp_path / "watched").rename(tmp_path / "drive-unplugged")

    await _refused(audit_id, "watched folder")

    assert dest.exists() and not source.parent.parent.exists()


class Stopped(BaseException):
    """The app is closed or loses power here: nothing after this runs."""


def _stop_at_move(
    monkeypatch: pytest.MonkeyPatch, number: int = 1, *, after: bool
) -> Callable[[], None]:
    """Stop at the `number`th file move, just before or after it. Returns how to start again."""
    real = executor._verified_move
    calls = 0

    def move(src: Path, dest: Path, known: str | None = None) -> tuple[str, str]:
        nonlocal calls
        calls += 1
        if calls < number:
            return real(src, dest, known)
        if after:
            real(src, dest, known)
        raise Stopped

    monkeypatch.setattr(executor, "_verified_move", move)
    return lambda: monkeypatch.setattr(executor, "_verified_move", real)


async def test_a_cut_between_the_move_and_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _undo(audit_id)
    mend()
    assert source.exists() and not dest.exists()  # moved, and nothing says so
    assert Path((await _asset(asset_id)).full_path) == dest.resolve()

    await _undo(audit_id)

    assert source.read_text(encoding="utf-8") == "moved"
    assert Path((await _asset(asset_id)).full_path) == source.resolve()
    assert len(await _entries("ROLLBACK")) == 1
    with pytest.raises(SafeExecutionError, match="already been reverted"):
        await _undo(audit_id)


async def test_a_file_that_is_in_neither_place_is_refused(tmp_path: Path) -> None:
    audit_id, source, dest, _ = await _moved(tmp_path)
    dest.rename(tmp_path / "elsewhere.txt")
    source.write_text("something else", encoding="utf-8")

    await _refused(audit_id, "no longer at")


async def test_undo_asked_twice_at_once(tmp_path: Path) -> None:
    audit_id, source, _, _ = await _moved(tmp_path)

    results = await asyncio.gather(_undo(audit_id), _undo(audit_id), return_exceptions=True)

    refused = [r for r in results if isinstance(r, Exception)]
    assert len(refused) == 1 and "already been reverted" in str(refused[0])
    assert len(await _entries("ROLLBACK")) == 1
    assert source.read_text(encoding="utf-8") == "moved"


async def _pair(tmp_path: Path, policy: MoveConflictPolicy) -> tuple[list[AuditLog], Path, Path]:
    """A move that set another file aside: its two entries, the old place and the new one."""
    _, source, dest, _ = await _moved(tmp_path, occupant="was here", policy=policy)
    async with AsyncSessionLocal() as db:
        logs = list((await db.scalars(select(AuditLog))).all())
    move = next(log for log in logs if log.source_path == str(source.resolve()))
    (aside,) = [log for log in logs if log.id != move.id]
    return [move, aside], source, dest


def _files(folder: Path) -> dict[str, str]:
    return {
        p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
        for p in folder.rglob("*")
        if p.is_file()
    }


BOTH_BACK = {"watched/in/a.txt": "moved", "watched/out/a.txt": "was here"}


@pytest.mark.parametrize("asked", [0, 1], ids=["the move", "the file set aside"])
@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_a_pair_is_undone_together_whichever_is_asked(
    tmp_path: Path, policy: MoveConflictPolicy, asked: int
) -> None:
    logs, _, _ = await _pair(tmp_path, policy)

    undone = await _undo(logs[asked].id)

    assert undone.details["reverted_audit_id"] == str(logs[asked].id)
    assert _files(tmp_path) == BOTH_BACK
    assert len(await _entries("ROLLBACK")) == 2
    with pytest.raises(SafeExecutionError, match="already been reverted"):
        await _undo(logs[1 - asked].id)


@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_a_pair_that_cannot_wholly_go_back_does_not_start(
    tmp_path: Path, policy: MoveConflictPolicy
) -> None:
    logs, _, _ = await _pair(tmp_path, policy)
    Path(logs[1].dest_path).write_text("edited since", encoding="utf-8")
    before = _files(tmp_path)

    await _refused(logs[0].id, "File changed")

    assert _files(tmp_path) == before


@pytest.mark.parametrize("done", [1, 2], ids=["after one move", "after both"])
async def test_a_cut_in_the_middle_of_a_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, done: int
) -> None:
    logs, _, _ = await _pair(tmp_path, MoveConflictPolicy.RENAME_EXISTING)
    move = logs[0]
    if done == 1:  # the app stopped with only the moved file back
        Path(move.dest_path).rename(move.source_path)
    else:
        mend = _stop_at_move(monkeypatch, 2, after=True)
        with pytest.raises(Stopped):
            await _undo(move.id)
        mend()

    await _undo(move.id)

    assert _files(tmp_path) == BOTH_BACK
    assert len(await _entries("ROLLBACK")) == 2


async def test_every_approval_records_what_undo_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "approval_mode", "manual")
    audit_id, _, _, _ = await _approved_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        details = (await db.get(AuditLog, audit_id)).details
    assert details["previous_status"] == AssetStatus.INBOX.value
    assert details["link_added"]["target_type"] == LinkTargetType.PROJECT.value


async def _record(like: uuid.UUID, path: Path, **values: Any) -> uuid.UUID:
    """One more file record at `path`, in the same watched folder as the asset `like`."""
    async with AsyncSessionLocal() as db:
        root_id = (await db.get(Asset, like)).root_id
        row = Asset(
            root_id=root_id,
            full_path=str(path.resolve()),
            filename=path.name,
            ext=path.suffix,
            **{"status": AssetStatus.MISSING, **values},
        )
        db.add(row)
        await db.commit()
        return row.id


async def _move(asset_id: uuid.UUID, dest: Path, **kwargs: Any) -> AuditLog:
    async with AsyncSessionLocal() as db:
        return await SafeExecutor.move_asset(db, await db.get(Asset, asset_id), dest, **kwargs)


async def test_a_vanished_files_record_does_not_block_undo(tmp_path: Path) -> None:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    gone = await _record(asset_id, source)

    undone = await _undo(audit_id)

    assert source.read_text(encoding="utf-8") == "moved" and not dest.exists()
    assert Path((await _asset(asset_id)).full_path) == source.resolve()
    kept = await _asset(gone)
    assert kept.status == AssetStatus.MISSING and kept.full_path != str(source.resolve())
    assert undone.details["gave_up_path"] == [
        {"asset_id": str(gone), "path": str(source.resolve())}
    ]


@pytest.mark.parametrize("status", [AssetStatus.MISSING, AssetStatus.INDEXED])
async def test_an_approved_move_onto_a_vanished_files_name(
    tmp_path: Path, status: AssetStatus
) -> None:
    _, _, dest, asset_id = await _moved(tmp_path)
    name = tmp_path / "watched" / "third" / "a.txt"
    gone = await _record(asset_id, name, status=status)  # INDEXED: not yet noticed as missing

    log = await _move(asset_id, name)

    assert name.read_text(encoding="utf-8") == "moved" and not dest.exists()
    assert Path((await _asset(asset_id)).full_path) == name.resolve()
    kept = await _asset(gone)
    assert kept.status == AssetStatus.MISSING and kept.full_path != str(name.resolve())
    assert (kept.missing_since is not None) == (status == AssetStatus.INDEXED)
    assert log.details["gave_up_path"] == [{"asset_id": str(gone), "path": str(name.resolve())}]


async def test_a_scan_still_finds_a_record_that_gave_up_its_path(tmp_path: Path) -> None:
    audit_id, source, _, asset_id = await _moved(tmp_path)
    old = tmp_path / "old-copy.txt"
    old.write_text("the vanished file", encoding="utf-8")
    gone = await _record(
        asset_id,
        source,
        size_bytes=old.stat().st_size,
        fast_hash=compute_fast_hash(old),
        sha256=compute_sha256(old),
    )
    await _undo(audit_id)
    back = tmp_path / "watched" / "found" / "a.txt"
    back.parent.mkdir()
    old.rename(back)

    async with AsyncSessionLocal() as db:
        root = await db.scalar(select(WatchedRoot))
        found = await upsert_single_file(db, root, back)

    assert found is not None and found.id == gone
    assert Path((await _asset(gone)).full_path) == back.resolve()


async def test_a_cut_undo_finishes_past_a_record_made_at_the_old_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_id, source, _, asset_id = await _moved(tmp_path)
    gone = await _record(asset_id, source)
    mend = _stop_at_move(monkeypatch, after=True)
    with pytest.raises(Stopped):
        await _undo(audit_id)
    mend()
    assert source.exists()

    await _undo(audit_id)

    assert Path((await _asset(asset_id)).full_path) == source.resolve()
    assert (await _asset(gone)).full_path != str(source.resolve())


@pytest.mark.parametrize("copy_at", ["old", "new"])
async def test_an_earlier_move_is_not_undone_before_the_later_one(
    tmp_path: Path, copy_at: str
) -> None:
    audit_id, source, dest, asset_id = await _moved(tmp_path)
    third = tmp_path / "watched" / "third" / "a.txt"
    later = await _move(asset_id, third)
    copy = source if copy_at == "old" else dest
    copy.write_text("moved", encoding="utf-8")  # the same content as the moved file

    await _refused(audit_id, "Undo the later move first")

    assert Path((await _asset(asset_id)).full_path) == third.resolve()
    assert third.exists() and copy.exists()
    copy.unlink()
    await _undo(later.id)
    await _undo(audit_id)
    assert Path((await _asset(asset_id)).full_path) == source.resolve()


@pytest.mark.parametrize("asked", [0, 1], ids=["the move", "the file set aside"])
@pytest.mark.parametrize("policy", SET_ASIDE)
async def test_the_record_of_a_file_set_aside_goes_with_it_and_comes_back(
    tmp_path: Path, policy: MoveConflictPolicy, asked: int
) -> None:
    _, _, dest, asset_id = await _moved(tmp_path, to="watched/first/a.txt")
    name = tmp_path / "watched" / "out" / "a.txt"
    name.parent.mkdir()
    name.write_text("was here", encoding="utf-8")
    other = await _record(asset_id, name, status=AssetStatus.INDEXED, sha256=compute_sha256(name))

    log = await _move(asset_id, name, conflict_policy=policy)

    aside = Path((await _asset(other)).full_path)
    assert aside != name.resolve() and aside.read_text(encoding="utf-8") == "was here"
    assert Path((await _asset(asset_id)).full_path) == name.resolve()

    await _undo([log.id, uuid.UUID(log.details["displaced_audit_id"])][asked])

    assert Path((await _asset(other)).full_path) == name.resolve()
    assert name.read_text(encoding="utf-8") == "was here"
    assert Path((await _asset(asset_id)).full_path) == dest.resolve()
