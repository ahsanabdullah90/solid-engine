"""The stale-file sweep only ever queues sorting for folders that are sorted ("full").

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetStatus, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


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


class _Redis:
    def __init__(self, first_time: bool) -> None:
        self.first_time = first_time
        self.jobs: list[str] = []

    async def set(self, key: str, value: str, nx: bool, ex: int) -> bool | None:
        return True if self.first_time else None

    async def enqueue_job(self, name: str, *args: str) -> None:
        self.jobs.append(args[0])


async def _stuck_files(tmp_path: Path, stored_level: str | None) -> dict[str, str]:
    """An INDEXED file in a "read" folder and one in a "full" folder, both long untouched."""
    (tmp_path / "reference").mkdir(exist_ok=True)
    (tmp_path / "work").mkdir()
    (tmp_path / "reference" / "manual.txt").write_text("read only", encoding="utf-8")
    (tmp_path / "work" / "plan.txt").write_text("sort me please", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(
            name="r", root_path=str(tmp_path.resolve()), folder_levels={"reference": "read"}
        )
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)
        await db.execute(
            update(Asset).values(
                status=AssetStatus.INDEXED,
                work_level=stored_level,
                updated_at=datetime.now(UTC) - timedelta(days=2),
            )
        )
        await db.commit()
        rows = (await db.execute(select(Asset.filename, Asset.id))).all()
    return {name: str(asset_id) for name, asset_id in rows}


async def _status(asset_id: str) -> AssetStatus:
    async with AsyncSessionLocal() as db:
        return (await db.get(Asset, asset_id)).status


@pytest.mark.parametrize("stored_level", ["read", None, "full"])  # empty or outdated too
async def test_only_full_folders_are_queued_for_sorting(
    tmp_path: Path, stored_level: str | None
) -> None:
    ids = await _stuck_files(tmp_path, stored_level)
    redis = _Redis(first_time=True)

    result = await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert result == {"requeued": 1, "failed": 0}
    assert redis.jobs == [ids["plan.txt"]]


async def test_a_read_folder_file_is_never_marked_error(tmp_path: Path) -> None:
    ids = await _stuck_files(tmp_path, "read")

    result = await arq_worker.stale_asset_sweep_job({"redis": _Redis(first_time=False)})

    assert result == {"requeued": 0, "failed": 1}
    assert await _status(ids["manual.txt"]) == AssetStatus.INDEXED
    assert await _status(ids["plan.txt"]) == AssetStatus.ERROR


async def test_many_read_files_do_not_crowd_out_the_full_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "reference").mkdir()
    for n in range(6):
        (tmp_path / "reference" / f"{n}.txt").write_text("r" * (n + 1), encoding="utf-8")
    ids = await _stuck_files(tmp_path, "read")
    monkeypatch.setattr(arq_worker, "STALE_LIMIT", 2)
    redis = _Redis(first_time=True)

    await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert redis.jobs == [ids["plan.txt"]]
