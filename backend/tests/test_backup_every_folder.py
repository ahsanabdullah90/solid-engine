# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""A paused folder is backed up; one that must not be copied is named, and the run is partial."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from test_api_routes import client  # noqa: F401

from app.db.models import Asset, AssetStatus, WatchedRoot
from app.db.session import AsyncSessionLocal
from app.modules.backups import runner as backup_runner
from app.modules.backups.runner import collect_backup_folders, set_aside_half_copies
from app.services import database_copy, ingestion
from app.services.executor import temp_name
from app.services.hashing import compute_sha256, in_a_bin, should_ignore
from app.services.quarantine_purge import _twin_is_good
from app.services.root_marker import write_marker

_DB_NAME = os.getenv("DATABASE_URL", "").rsplit("/", 1)[-1]
needs_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="needs a test database",
)


async def _root(folder: Path, name: str, **values: Any) -> WatchedRoot:
    folder.mkdir()
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name=name, root_path=str(folder), **values)
        db.add(root)
        await db.commit()
    return root


@needs_db
async def test_a_paused_folder_is_backed_up_and_a_strange_one_is_named(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    paused = await _root(tmp_path / "paused", "Paused", enabled=False, last_reconciled_at=now)
    write_marker(tmp_path / "paused", str(paused.id))
    strange = await _root(tmp_path / "strange", "Strange", last_reconciled_at=now)
    write_marker(tmp_path / "strange", str(paused.id))  # another folder's mark
    await _root(tmp_path / "unmarked", "Unmarked", last_reconciled_at=now)

    async with AsyncSessionLocal() as db:
        found = {f["path"]: f for f in await collect_backup_folders(db)}

    assert not found[paused.root_path].get("left_out")
    assert "not recognised" in found[strange.root_path]["left_out"]
    assert "not recognised" in found[str(tmp_path / "unmarked")]["left_out"]


def test_a_dump_the_drive_cannot_confirm_does_not_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dump = tmp_path / f"solid_engine_x{database_copy.UNVERIFIED_SUFFIX}"

    def write(cmd: Any, **kwargs: Any) -> Any:
        kwargs["stdout"].write(b"a dump")
        return type("Done", (), {"returncode": 0, "stderr": b""})()

    def cannot(_: int) -> None:
        raise OSError("not supported")

    monkeypatch.setattr(database_copy.subprocess, "run", write)
    monkeypatch.setattr(database_copy, "pg_restore_list", lambda *_: (True, "ok"))
    monkeypatch.setattr(database_copy.os, "fsync", cannot)

    result = database_copy.dump_and_verify(["pg_dump"], None, dump, 60)

    assert result["status"] == "warning" and not result["verified"]
    assert dump.exists() and result["dump_path"] == str(dump)


def test_a_bin_is_always_left_alone(tmp_path: Path) -> None:
    for name in ("$RECYCLE.BIN", "$Recycle.Bin", "System Volume Information", ".Trash-1000"):
        assert should_ignore(tmp_path / name / "a.txt", tmp_path, [])
    assert not should_ignore(tmp_path / "Recycle" / "a.txt", tmp_path, [])
    assert in_a_bin(tmp_path / ".trashes" / "a.txt")


async def test_a_failed_drop_leaves_a_file_it_did_not_make(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    there = tmp_path / temp_name("a.txt", ".solid_tmp")
    there.write_bytes(b"not ours")

    async def chunks() -> Any:
        yield b"words"

    with pytest.raises(FileExistsError):
        await ingestion.save_dropped_file(
            WatchedRoot(name="x", root_path=str(tmp_path), enabled=True), "a.txt", chunks()
        )

    assert there.read_bytes() == b"not ours"


def test_a_half_copy_never_replaces_a_file(tmp_path: Path) -> None:
    source, dest = tmp_path / "source", tmp_path / "dest"
    for folder in (source, dest):
        folder.mkdir()
    (source / "a.txt").write_bytes(b"the whole file")
    (dest / "a.txt").write_bytes(b"half")
    (dest / "a.txt.unfinished").write_bytes(b"earlier")

    renamed = set_aside_half_copies(source, dest, 0)

    assert [p.name for p in renamed] == ["a.txt.2.unfinished"]
    assert (dest / "a.txt.unfinished").read_bytes() == b"earlier"


def test_a_copy_in_a_bin_is_not_a_copy_that_remains(tmp_path: Path) -> None:
    for name in ("kept", "$RECYCLE.BIN"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.txt").write_bytes(b"words")
    digest = compute_sha256(tmp_path / "kept" / "a.txt")

    assert _twin_is_good(str(tmp_path / "kept" / "a.txt"), 5, None, digest, True)
    assert not _twin_is_good(str(tmp_path / "$RECYCLE.BIN" / "a.txt"), 5, None, digest, True)


@needs_db
async def test_a_paused_folder_that_is_not_there_is_named_and_the_run_stays_ok(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = await _root(tmp_path / "gone", "Old drive", enabled=False)
    (tmp_path / "gone").rmdir()
    monkeypatch.setattr(
        backup_runner, "backup_profile", lambda t: {"robocopy": True, "windows": True}
    )
    monkeypatch.setattr(
        backup_runner, "mirror_project_folder", lambda *a, **k: {"status": "skipped"}
    )

    async with AsyncSessionLocal() as db:
        report = await backup_runner._run_cycle(db, str(tmp_path / "usb"), False, True, 14)

    assert report["status"] == "ok" and report["paused_not_there"] == ["Old drive (watched folder)"]
    assert "Paused and not there" in report["reason"]

    async with AsyncSessionLocal() as db:  # watched and not there: still partial, as before
        (await db.get(WatchedRoot, gone.id)).enabled = True
        await db.commit()
        report = await backup_runner._run_cycle(db, str(tmp_path / "usb"), False, True, 14)

    assert report["status"] != "ok" and "Old drive" in report["reason"]


@needs_db
async def test_a_file_thrown_into_a_bin_is_missing_until_it_is_put_back(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    folder = tmp_path / "drive"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"words")
    created = await client.post("/api/roots", json={"name": "Drive", "root_path": str(folder)})
    scan = f"/api/roots/{created.json()['id']}/reconcile"
    await client.post(scan)
    bin_folder = folder / "$RECYCLE.BIN"
    bin_folder.mkdir()
    (folder / "a.txt").rename(bin_folder / "a.txt")
    async with AsyncSessionLocal() as db:  # an older scan may have followed it into the bin
        asset = (await db.scalars(select(Asset))).one()
        asset.full_path, record = str((bin_folder / "a.txt").resolve()), asset.id
        asset.sha256 = compute_sha256(bin_folder / "a.txt")  # as after its first reading
        await db.commit()

    await client.post(scan)
    async with AsyncSessionLocal() as db:
        assert (await db.get(Asset, record)).status == AssetStatus.MISSING

    (bin_folder / "a.txt").rename(folder / "a.txt")
    await client.post(scan)
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset))).one()
        assert asset.id == record and asset.status != AssetStatus.MISSING
        assert asset.full_path == str((folder / "a.txt").resolve())
