"""A file read while a module was off ends up as if the module had never been off.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, Base, WatchedRoot
from app.db.models_expiry import TrackedExpiry
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services import module_state
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


async def _fresh_database() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    await _fresh_database()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _set_off(*modules: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value=list(modules)))
        await db.commit()


async def _scan_and_read(folder: Path, files: dict[str, str]) -> None:
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(folder.resolve()))
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        ids = (await db.scalars(select(Asset.id).order_by(Asset.filename))).all()
    for asset_id in ids:
        result = await arq_worker.extract_and_embed_job({}, str(asset_id))
        assert result["status"] == "indexed", result


async def _left_out() -> dict[str, list[str]]:
    async with AsyncSessionLocal() as db:
        rows = await db.execute(select(Asset.filename, Asset.skipped_steps))
        return {name: steps for name, steps in rows.all()}


PASSPORT = {"passport.txt": "Passport. Date of expiry: 1 May 2031."}


async def _expiries() -> list[tuple[Any, str]]:
    async with AsyncSessionLocal() as db:
        rows = (await db.scalars(select(TrackedExpiry))).all()
        return sorted((row.expires_on, row.document_type) for row in rows)


async def test_expiry_dates_read_while_off_are_found_when_on_again(tmp_path: Path) -> None:
    await _scan_and_read(tmp_path / "never_off", PASSPORT)
    never_off = await _expiries()
    assert never_off, "the sample must have a date to find"

    await _fresh_database()
    await _set_off("expiry-dates")
    await _scan_and_read(tmp_path / "off", PASSPORT)
    assert await _expiries() == []
    assert await _left_out() == {"passport.txt": ["expiry-dates"]}
    assert (await arq_worker.catch_up_skipped_steps_job({}))["done"] == {}  # still off

    await _set_off()
    assert (await arq_worker.catch_up_skipped_steps_job({}))["done"] == {"expiry-dates": 1}
    assert await _expiries() == never_off
    assert await _left_out() == {"passport.txt": []}
    assert (await arq_worker.catch_up_skipped_steps_job({}))["done"] == {"expiry-dates": 0}
