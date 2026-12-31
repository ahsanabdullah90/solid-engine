"""Waiting is not being stuck: a file waiting to be read or sorted is never marked failed."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from arq.connections import ArqRedis
from sqlalchemy import func, select, update
from test_module_catch_up import _fresh_database
from test_rename_recovery import pytestmark as pytestmark

from app.db.models import Asset, AssetStatus, WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, engine
from app.services import job_queue
from app.services.incidents import record_incident
from app.services.workload import WATCHER_PAUSE_KEY
from app.watcher.reconciler import reconcile_root
from app.workers import arq_worker

REAL_WAITING = job_queue.waiting_arguments


class _Redis:
    """Counts and marks as Redis does; the queue holds what was put in it."""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.jobs: list[str] = []

    async def get(self, key: str) -> None:
        return None

    async def set(self, key: str, value: str, nx: bool = False, ex: int = 0) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = 1
        return True

    async def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def expire(self, key: str, seconds: int) -> None:
        return None

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    async def decr(self, key: str) -> None:
        self.values[key] -= 1

    async def enqueue_job(self, name: str, *args: str, **_: object) -> None:
        self.jobs.append(args[0])


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    await _fresh_database()
    yield
    await engine.dispose()


async def _folder(tmp_path: Path, count: int) -> None:
    for n in range(count):
        (tmp_path / f"{n}.txt").write_text(f"note number {n}", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="w", root_path=str(tmp_path.resolve()))
        db.add(root)
        await db.commit()
        await reconcile_root(db, root)


async def _many_waiting(tmp_path: Path, count: int) -> None:
    """As `_folder`, but one file is found by a scan and the rows of the others are copies."""
    await _folder(tmp_path, 1)
    columns = [c.name for c in Asset.__table__.columns if c.name != "id" and c.computed is None]
    async with AsyncSessionLocal() as db:
        first = await db.scalar(select(Asset))
        for n in range(1, count):
            file = tmp_path / f"{n}.txt"
            file.write_text(f"note number {n}", encoding="utf-8")
            row = {name: getattr(first, name) for name in columns}
            row["filename"] = file.name
            row["full_path"] = str(Path(first.full_path).with_name(file.name))
            db.add(Asset(**row))
        await db.commit()


async def _a_day_old(**values: object) -> None:
    async with AsyncSessionLocal() as db:
        old = datetime.now(UTC) - timedelta(days=1)
        await db.execute(update(Asset).values(updated_at=old, created_at=old, **values))
        await db.commit()


async def _count(model: type, *where: object) -> int:
    async with AsyncSessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(model).where(*where))


@pytest.mark.parametrize("paused", [True, False])
async def test_a_thousand_files_waiting_a_day_stay_new_with_no_alert(
    tmp_path: Path, paused: bool
) -> None:
    await _many_waiting(tmp_path, 1000)
    await _a_day_old()
    if paused:
        async with AsyncSessionLocal() as db:
            db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=[]))
            await db.commit()
    redis = _Redis()

    for _ in range(3):
        result = await arq_worker.stale_asset_sweep_job({"redis": redis})
        assert result == {"requeued": 0, "failed": 0}

    assert redis.jobs == []
    assert await _count(Asset, Asset.status == AssetStatus.NEW) == 1000
    assert await _count(SystemIncident) == 0


async def test_a_file_cut_in_the_middle_is_read_again(tmp_path: Path) -> None:
    await _folder(tmp_path, 1)
    await _a_day_old()
    redis = _Redis()
    async with AsyncSessionLocal() as db:
        asset = await db.scalar(select(Asset))
    redis.values[arq_worker.BEGUN_KEY.format(asset.id)] = 1  # begun, and the power went

    await arq_worker.read_new_files_job({"redis": redis})

    assert await _count(Asset, Asset.status == AssetStatus.INDEXED) == 1
    assert arq_worker.BEGUN_KEY.format(asset.id) not in redis.values


async def test_a_file_whose_reading_never_ends_is_set_aside(tmp_path: Path) -> None:
    await _folder(tmp_path, 2)
    redis = _Redis()
    async with AsyncSessionLocal() as db:
        bad = await db.scalar(select(Asset).where(Asset.filename == "0.txt"))
    redis.values[arq_worker.BEGUN_KEY.format(bad.id)] = arq_worker.READ_BEGINS

    await arq_worker.read_new_files_job({"redis": redis})

    async with AsyncSessionLocal() as db:
        statuses = dict((await db.execute(select(Asset.filename, Asset.status))).all())
    assert statuses == {"0.txt": AssetStatus.ERROR, "1.txt": AssetStatus.INDEXED}
    assert await _count(SystemIncident, SystemIncident.error_code == "STALE_ASSET") == 1
    assert arq_worker.BEGUN_KEY.format(bad.id) not in redis.values  # a retry starts afresh


async def test_a_stop_during_a_reading_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _folder(tmp_path, 1)
    async with AsyncSessionLocal() as db:
        key = arq_worker.BEGUN_KEY.format(await db.scalar(select(Asset.id)))
    redis = _Redis()
    monkeypatch.setattr(arq_worker, "STOP_LOOK_SECONDS", 0.01)

    async def cut_off(*args: object) -> None:
        assert redis.values[key] == 1
        arq_worker.stop_asked.set()
        for _ in range(200):  # taken back while the file is still being read
            if redis.values[key] == 0:
                break
            await asyncio.sleep(0.01)
        assert redis.values[key] == 0
        raise asyncio.CancelledError

    monkeypatch.setattr(arq_worker, "_picture_hash", cut_off)

    for _ in range(4):
        try:
            with pytest.raises(asyncio.CancelledError):
                await arq_worker.read_new_files_job({"redis": redis})
        finally:
            arq_worker.stop_asked.clear()
        assert redis.values[key] == 0

    assert await _count(Asset, Asset.status == AssetStatus.NEW) == 1
    assert await _count(SystemIncident) == 0


async def test_a_file_the_time_limit_cuts_off_is_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _folder(tmp_path, 1)
    async with AsyncSessionLocal() as db:
        key = arq_worker.BEGUN_KEY.format(await db.scalar(select(Asset.id)))
    redis = _Redis()

    async def cut_off(*args: object) -> None:
        raise asyncio.CancelledError  # the job's time limit: no stop was asked for

    monkeypatch.setattr(arq_worker, "_picture_hash", cut_off)

    for tries in range(1, arq_worker.READ_BEGINS + 1):
        with pytest.raises(asyncio.CancelledError):
            await arq_worker.read_new_files_job({"redis": redis})
        assert redis.values[key] == tries
    await arq_worker.read_new_files_job({"redis": redis})

    assert await _count(Asset, Asset.status == AssetStatus.ERROR) == 1
    assert await _count(SystemIncident, SystemIncident.error_code == "STALE_ASSET") == 1


async def test_a_sort_still_in_the_queue_is_left_alone(
    tmp_path: Path, nothing_in_the_queue: set[str]
) -> None:
    await _folder(tmp_path, 3)
    await _a_day_old(status=AssetStatus.INDEXED)
    async with AsyncSessionLocal() as db:
        ids = [str(i) for i in await db.scalars(select(Asset.id))]
    nothing_in_the_queue.update(ids[:2])
    redis = _Redis()

    result = await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert result == {"requeued": 1, "failed": 0}
    assert redis.jobs == ids[2:]


async def test_the_sweep_waits_when_reading_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _folder(tmp_path, 1)
    await _a_day_old(status=AssetStatus.INDEXED)

    async def on_battery(ctx: dict) -> str:
        return "battery"

    monkeypatch.setattr(arq_worker, "_heavy_blocked", on_battery)
    redis = _Redis()

    result = await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert result == {"requeued": 0, "failed": 0} and redis.jobs == []


async def test_files_failed_for_waiting_are_read_again_once(tmp_path: Path) -> None:
    await _folder(tmp_path, 3)
    async with AsyncSessionLocal() as db:
        await db.execute(update(Asset).values(status=AssetStatus.ERROR))
        await db.commit()
        ids = dict((await db.execute(select(Asset.filename, Asset.id))).all())
    for name, code in (
        ("0.txt", "STALE_ASSET"),
        ("1.txt", "STALE_ASSET"),
        ("1.txt", "ARQ_MAX_RETRIES"),
    ):
        await record_incident(
            service="worker",
            severity=IncidentSeverity.ERROR,
            error_code=code,
            message=f"{code} for {name}",
            context={"asset_id": str(ids[name])},
        )

    assert await arq_worker.read_waiting_errors_again() == 1

    async with AsyncSessionLocal() as db:
        statuses = dict((await db.execute(select(Asset.filename, Asset.status))).all())
    assert statuses["0.txt"] == AssetStatus.NEW
    assert statuses["1.txt"] == statuses["2.txt"] == AssetStatus.ERROR
    assert await arq_worker.read_waiting_errors_again() == 0


async def test_the_queue_is_read_from_redis() -> None:
    pool: ArqRedis = await job_queue.connect()
    try:
        await pool.delete(pool.default_queue_name)
        await pool.enqueue_job("classify_asset_job", "one")
        await pool.enqueue_job("classify_asset_job", "later", _defer_by=600)
        await pool.enqueue_job("extract_and_embed_job", "other")

        found = await REAL_WAITING(pool, "classify_asset_job")

        assert found == {"one", "later"}
    finally:
        await pool.delete(pool.default_queue_name)
        await pool.aclose()
