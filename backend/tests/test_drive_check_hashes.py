"""A drive check stores first hashes without touching change times or stale rows.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, Base, WatchedRoot
from app.db.models_system import StorageVolume, VolumeKind
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services import storage_volumes
from app.watcher.reconciler import reconcile_root

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

LONG_AGO = datetime.now(UTC) - timedelta(days=30)


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _drive_with_two_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    """Two listed files without a hash, on a connected made-up drive."""
    (tmp_path / "a.txt").write_text("one", encoding="utf-8")
    (tmp_path / "b.txt").write_text("three", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="made-up", root_path=str(tmp_path), enabled=True, local_only=True)
        volume = StorageVolume(mount_point=str(tmp_path), kind=VolumeKind.FIXED, is_online=True)
        db.add_all([root, volume])
        await db.commit()
        await reconcile_root(db, root)
        await db.execute(update(Asset).values(sha256=None, updated_at=LONG_AGO))
        await db.commit()

    async def roots_on_it(db: object, vol: object) -> list[WatchedRoot]:
        return [root]

    monkeypatch.setattr(storage_volumes, "_roots_on_volume", roots_on_it)
    return volume.id


async def _files() -> dict[str, Asset]:
    async with AsyncSessionLocal() as db:
        return {a.filename: a for a in (await db.scalars(select(Asset))).all()}


async def test_first_hashes_leave_the_change_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume_id = await _drive_with_two_files(tmp_path, monkeypatch)

    async with AsyncSessionLocal() as db:
        report = await storage_volumes.verify_volume(db, volume_id)

    assert report["baselined"] == 2
    for asset in (await _files()).values():
        assert asset.sha256 and asset.updated_at == LONG_AGO, asset.filename


async def test_a_file_rescanned_during_the_check_gets_no_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume_id = await _drive_with_two_files(tmp_path, monkeypatch)

    async with AsyncSessionLocal() as db:
        load = db.scalars

        async def load_then_rescan(statement: object) -> object:
            found = await load(statement)
            async with AsyncSessionLocal() as other:  # a scan records a newer a.txt meanwhile
                await other.execute(
                    update(Asset).where(Asset.filename == "a.txt").values(size_bytes=999)
                )
                await other.commit()
            return found

        monkeypatch.setattr(db, "scalars", load_then_rescan)
        report = await storage_volumes.verify_volume(db, volume_id)

    files = await _files()
    assert files["a.txt"].sha256 is None and files["b.txt"].sha256
    assert report["baselined"] == 1 and report["changed"] == 1
