"""The purge counts a file's age from the day it was set aside, and from nothing else.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetStatus, AuditLog, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services import quarantine_purge
from app.services.executor import SafeExecutor
from app.watcher.reconciler import reconcile_root

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

LONG_AGO = datetime.now(UTC) - timedelta(days=90)
MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0013_quarantined_at.py"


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


async def _listed(tmp_path: Path) -> object:
    (tmp_path / "a.txt").write_text("made-up words", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="made-up", root_path=str(tmp_path), enabled=True, local_only=True)
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        return root.id


async def _asset() -> Asset:
    async with AsyncSessionLocal() as db:
        return (await db.scalars(select(Asset))).one()


async def _set_aside() -> AuditLog:
    async with AsyncSessionLocal() as db:
        asset = (await db.scalars(select(Asset))).one()
        return await SafeExecutor.quarantine_asset(db, asset, reason="test")


async def test_the_date_starts_on_quarantine_and_again_after_a_restore(tmp_path: Path) -> None:
    await _listed(tmp_path)
    log = await _set_aside()
    first = (await _asset()).quarantined_at
    assert first is not None and datetime.now(UTC) - first < timedelta(minutes=1)

    async with AsyncSessionLocal() as db:
        await SafeExecutor.rollback_audit_log(db, log.id)
    assert (await _asset()).quarantined_at is None

    await _set_aside()
    assert (await _asset()).quarantined_at > first


async def test_a_later_change_to_the_row_leaves_the_date_alone(tmp_path: Path) -> None:
    root_id = await _listed(tmp_path)
    await _set_aside()
    before = (await _asset()).quarantined_at

    async with AsyncSessionLocal() as db:
        await reconcile_root(db, await db.get(WatchedRoot, root_id))
        await db.execute(update(Asset).values(sha256=None))  # moves updated_at
        await db.commit()

    asset = await _asset()
    assert asset.quarantined_at == before
    assert asset.updated_at > before
    async with AsyncSessionLocal() as db:
        row = (await quarantine_purge.list_quarantine_queue(db))["items"][0]
    assert row["quarantined_at"] == before.isoformat() and row["age_days"] == 0


async def test_a_file_with_no_date_is_never_purged(tmp_path: Path) -> None:
    await _listed(tmp_path)
    await _set_aside()
    async with AsyncSessionLocal() as db:
        await db.execute(update(Asset).values(quarantined_at=None, updated_at=LONG_AGO))
        await db.commit()
        asset = (await db.scalars(select(Asset))).one()
        result = await quarantine_purge.purge_quarantined_assets(
            db,
            asset_ids=[asset.id],
            confirm_phrase=quarantine_purge.PURGE_CONFIRM_PHRASE,
            acknowledged_ids=[asset.id],
        )
        row = (await quarantine_purge.list_quarantine_queue(db))["items"][0]

    assert result["purged"] == []
    assert result["skipped"][0]["reason"] == "quarantine_date_unknown"
    assert Path(asset.full_path).is_file()
    assert row["quarantined_at"] is None and row["age_days"] == 0 and not row["is_expired"]


@pytest.mark.parametrize("has_audit_entry", [True, False])
async def test_the_upgrade_dates_files_already_in_quarantine(
    tmp_path: Path, has_audit_entry: bool
) -> None:
    spec = importlib.util.spec_from_file_location("quarantined_at_migration", MIGRATION)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    await _listed(tmp_path)
    log = await _set_aside()
    changed = datetime.now(UTC) - timedelta(days=3)
    async with AsyncSessionLocal() as db:
        await db.execute(update(Asset).values(quarantined_at=None, updated_at=changed))
        if not has_audit_entry:
            await db.execute(update(AuditLog).values(dest_path="elsewhere"))
        await db.commit()

    async with AsyncSessionLocal() as db:
        await db.execute(text(migration.BACKFILL))
        await db.commit()

    asset = await _asset()
    assert asset.status == AssetStatus.QUARANTINED
    assert asset.quarantined_at == (log.created_at if has_audit_entry else changed)
