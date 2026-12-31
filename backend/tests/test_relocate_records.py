"""A folder that changed place: its files, sealed items and undo follow it."""

from __future__ import annotations

import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from test_approval_truth import (
    _database,  # noqa: F401 - the database fixture
    _decide,
    _proposed_move,
)
from test_approval_truth import pytestmark as pytestmark  # needs a database

from app.db.models import Asset, AuditLog, Project, WatchedRoot
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.models_system import AppSetting
from app.db.models_vault import VaultItem
from app.db.session import AsyncSessionLocal
from app.services import folder_records, relocate
from app.services.executor import SafeExecutor


@pytest.fixture(autouse=True)
def dumps(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    kept: list[int] = []

    def dump(_folder: str, keep_latest: int) -> dict:
        kept.append(keep_latest)
        return {"status": "ok"}

    monkeypatch.setattr(relocate, "backup_postgres_db", dump)
    return kept


async def _relocate(root_id: uuid.UUID, to: Path) -> dict:
    async with AsyncSessionLocal() as db:
        return await relocate.relocate_root(db, await db.get(WatchedRoot, root_id), to)


async def test_windows_paths_move_by_whole_names_and_any_capitals() -> None:
    old = f"C:\\Made up\\{uuid.uuid4().hex}\\Docs"
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="Docs", root_path=old)
        other = WatchedRoot(name="Docs2", root_path=old + "2")
        nested = WatchedRoot(name="Inner", root_path=old + "\\Inner")
        db.add_all([root, other, nested])
        await db.flush()
        files = {
            "mine": Asset(
                root_id=root.id,
                filename="a",
                ext="",
                size_bytes=1,
                full_path=old.upper() + "\\Sub\\a.txt",
            ),
            "beside": Asset(
                root_id=other.id, filename="b", ext="", size_bytes=1, full_path=old + "2\\b.txt"
            ),
            "nested": Asset(
                root_id=nested.id,
                filename="c",
                ext="",
                size_bytes=1,
                full_path=old + "\\Inner\\c.txt",
            ),
        }
        db.add_all(files.values())
        await db.flush()
        item = VaultItem(
            original_path=old + "\\sealed.txt",
            vault_path=old + "\\.solid_vault\\x.age",
            original_filename="sealed.txt",
            plaintext_sha256="0" * 64,
            ciphertext_sha256="1" * 64,
            original_size_bytes=1,
            encrypted_size_bytes=1,
        )
        db.add(item)
        await db.commit()

        count, stayed = await folder_records.move_records(db, root, "/new/place")
        await db.commit()
        for row in [*files.values(), item]:
            await db.refresh(row)

    assert count == 1 and stayed == [old + "\\Inner"]
    assert files["mine"].full_path == str(Path("/new/place", "Sub", "a.txt"))
    assert files["beside"].full_path == old + "2\\b.txt"
    assert files["nested"].full_path == old + "\\Inner\\c.txt"
    assert item.original_path == str(Path("/new/place/sealed.txt"))
    assert item.vault_path == str(Path("/new/place/.solid_vault/x.age"))


async def test_a_quarantine_can_be_undone_after_the_folder_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dumps: list[int]
) -> None:
    _, _, watched, root_id = await _proposed_move(tmp_path, monkeypatch)
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset).where(Asset.root_id == root_id))).one()
        entry = await SafeExecutor.quarantine_asset(db, asset, reason="made up")
        entry_id, written = entry.id, (entry.source_path, entry.dest_path)
        db.add(AppSetting(key="backup_keep_db_copies", value=30))
        await db.commit()
    moved = tmp_path / "moved"
    shutil.move(watched, moved)

    await _relocate(root_id, moved)
    async with AsyncSessionLocal() as db:
        await SafeExecutor.rollback_audit_log(db, entry_id)
        entry = await db.get(AuditLog, entry_id)
        path = await db.scalar(select(Asset.full_path).where(Asset.root_id == root_id))

    assert (moved / "plan.txt").read_text(encoding="utf-8") == "Renovation plan"
    assert path == str(moved / "plan.txt")
    assert (entry.source_path, entry.dest_path) == written  # the record stays as written
    assert not watched.exists()
    assert dumps == [30]


async def test_an_approved_move_can_be_undone_after_the_folder_moved_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal_id, _, watched, root_id = await _proposed_move(tmp_path, monkeypatch)
    await _decide(proposal_id)
    first, second = tmp_path / "first", tmp_path / "second"
    shutil.move(watched, first)
    await _relocate(root_id, first)
    shutil.move(first, second)
    await _relocate(root_id, second)

    async with AsyncSessionLocal() as db:
        entry = await db.scalar(
            select(AuditLog).where(
                AuditLog.proposal_id == proposal_id, AuditLog.action_type == "MOVE"
            )
        )
        await SafeExecutor.rollback_audit_log(db, entry.id)

    assert (second / "plan.txt").is_file()


async def test_project_folders_and_offloaded_files_follow(tmp_path: Path) -> None:
    old = f"C:\\Made up\\{uuid.uuid4().hex}"
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="Docs", root_path=old)
        own = Project(name="Own", slug="own", canonical_folder=old.upper())
        deep = Project(name="Deep", slug="deep", canonical_folder=old + "\\Work")
        away = Project(name="Away", slug="away", canonical_folder=old + " 2\\Work")
        db.add_all([root, own, deep, away])
        await db.flush()
        cloud = CloudReconciliationRecord(
            local_path=old + "\\a.txt",
            offloaded_quarantine_path=old + "\\.solid_quarantine\\a.txt",
            remote_name="made-up",
            remote_path="a.txt",
            state=CloudSyncState.LOCAL_OFFLOADED,
            filename="a.txt",
        )
        db.add(cloud)
        await db.commit()

        await folder_records.move_records(db, root, "/new/place")
        await db.commit()
        for row in (own, deep, away, cloud):
            await db.refresh(row)

    assert own.canonical_folder == str(Path("/new/place"))
    assert deep.canonical_folder == str(Path("/new/place/Work"))
    assert away.canonical_folder == old + " 2\\Work"
    assert cloud.local_path == str(Path("/new/place/a.txt"))
    assert cloud.offloaded_quarantine_path == str(Path("/new/place/.solid_quarantine/a.txt"))


async def test_undo_in_an_inner_folder_that_stayed_looks_where_it_is(
    tmp_path: Path,
) -> None:
    old = str(tmp_path / "outer")
    since = datetime.now(UTC) - timedelta(days=1)
    async with AsyncSessionLocal() as db:
        db.add(
            AuditLog(
                action_type="ROOT_RELOCATED",
                source_path=old,
                dest_path=str(tmp_path / "new"),
                details={"nested": [str(tmp_path / "outer" / "inner")]},
                reversible=False,
            )
        )
        await db.commit()
        stayed = await folder_records.present_place(db, str(Path(old, "inner", "a.txt")), since)
        went = await folder_records.present_place(db, str(Path(old, "b.txt")), since)

    assert stayed == str(Path(old, "inner", "a.txt"))
    assert went == str(tmp_path / "new" / "b.txt")
