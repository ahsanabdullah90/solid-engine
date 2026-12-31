"""Faults the 20,000-file rehearsal found."""

import asyncio
import errno
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from test_api_routes import _WorkerRedis
from test_rename_recovery import _add_root, _asset, _count, _database, _scan  # noqa: F401
from test_rename_recovery import pytestmark as pytestmark  # needs a database

from app.api import routes_ops
from app.db.models import Asset, AssetStatus, WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal
from app.services import pc_faults
from app.services.workload import WATCHER_PAUSE_KEY, stop_asked
from app.watcher import reconciler
from app.workers import arq_worker


async def test_the_daily_catch_up_reads_the_queues_bytes() -> None:
    redis = _WorkerRedis()
    now = datetime.now(UTC).isoformat()
    for name in arq_worker.DAILY_JOB_MINUTE:
        await redis.set(f"solid_engine:daily_ran:{name}", now)
    assert await arq_worker.catch_up_daily_jobs_job({"redis": redis}) == {"enqueued": []}


@pytest.mark.parametrize("name", ["a.txt", "a.exe"])  # read, and only listed
async def test_a_file_listed_by_someone_else_meanwhile_is_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    path = tmp_path / name
    path.write_text("garden")
    root_id = await _add_root(tmp_path)
    real = reconciler._add_new

    async def beaten_to_it(db, asset):
        async with AsyncSessionLocal() as other:  # another scan commits the same path first
            root = await other.get(WatchedRoot, root_id)
            monkeypatch.setattr(reconciler, "_add_new", real)
            await reconciler.upsert_single_file(other, root, path)
        return await real(db, asset)

    monkeypatch.setattr(reconciler, "_add_new", beaten_to_it)
    await _scan(root_id)
    assert await _count() == 1
    assert (await _asset(path)).status in (AssetStatus.NEW, AssetStatus.INDEXED)


async def test_one_run_reads_more_than_one_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arq_worker, "READ_BATCH", 2)
    for number in range(5):
        (tmp_path / f"{number}.txt").write_text(f"garden {number}")
    await _scan(await _add_root(tmp_path))
    result = await arq_worker.read_new_files_job({"redis": _WorkerRedis()})
    assert result == {"status": "ok", "read": 5, "waiting": 0}


async def test_two_scans_together_run_one_and_mark_nothing_missing(tmp_path: Path) -> None:
    for number in range(30):
        (tmp_path / f"{number}.txt").write_text(f"garden {number}")
    root_id = await _add_root(tmp_path)

    async def scan() -> dict:
        async with AsyncSessionLocal() as db:
            return await reconciler.reconcile_root(db, await db.get(WatchedRoot, root_id))

    async def add_files() -> None:
        for number in range(30, 40):
            (tmp_path / f"{number}.txt").write_text(f"garden {number}")
            await asyncio.sleep(0.005)

    first, second, _ = await asyncio.gather(scan(), scan(), add_files())
    told = [found for found in (first, second) if found.get("already_running")]
    assert len(told) == 1
    assert (first["missing"], second["missing"]) == (0, 0)
    await scan()  # the lock was given back, and the late files are listed
    assert await _count() == 40
    async with AsyncSessionLocal() as db:
        statuses = set((await db.scalars(select(Asset.status))).all())
    assert statuses == {AssetStatus.NEW}


async def test_a_scan_that_fails_leaves_an_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_text("garden")
    root_id = await _add_root(tmp_path)

    async def broken(*args, **kwargs):
        raise OSError("the disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(reconciler, "upsert_single_file", broken)
        for _ in range(2):  # the night's scan is tried again every hour
            with pytest.raises(OSError):
                await _scan(root_id)
    async with AsyncSessionLocal() as db:
        codes = (await db.scalars(select(SystemIncident.error_code))).all()
    assert codes == ["SCAN_FAILED"]
    await _scan(root_id)  # the lock was given back, and a good scan closes the alert
    async with AsyncSessionLocal() as db:
        closed = (await db.scalars(select(SystemIncident.resolved_at))).all()
    assert len(closed) == 1 and closed[0] is not None
    async with AsyncSessionLocal() as db:
        names = sorted((await db.scalars(select(Asset.filename))).all())
    assert "a.txt" in names  # the alert's own log file may sit in the test's folder too


@pytest.mark.parametrize("why", ["stop", "pause", "question"])
async def test_reading_gives_way_between_two_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    for number in range(4):
        (tmp_path / f"{number}.txt").write_text(f"garden {number}")
    await _scan(await _add_root(tmp_path))
    real = arq_worker.extract_and_embed_job
    order: list[str] = []
    asked: list[asyncio.Task] = []

    async def question() -> None:
        async with arq_worker.heavy_lock:
            order.append("question")

    async def read_then_interrupt(ctx, asset_id):
        result = await real(ctx, asset_id)
        order.append("file")
        if len(order) == 1:
            if why == "stop":
                stop_asked.set()
            elif why == "pause":
                async with AsyncSessionLocal() as db:
                    db.add(AppSetting(key=WATCHER_PAUSE_KEY, value=True))
                    await db.commit()
            else:
                asked.append(asyncio.create_task(question()))
                await asyncio.sleep(0)
        return result

    monkeypatch.setattr(arq_worker, "extract_and_embed_job", read_then_interrupt)
    try:
        await arq_worker.read_new_files_job({"redis": _WorkerRedis()})
    finally:
        stop_asked.clear()
    if why == "question":
        await asked[0]
        assert order == ["file", "question", "file", "file", "file"]
    else:
        assert order == ["file"]


async def test_scan_now_says_a_scan_is_already_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_id = await _add_root(tmp_path)

    async def busy(db, root):
        return {"scanned": 0, "missing": 0, "skipped_repos": 0, "already_running": 1}

    monkeypatch.setattr(routes_ops, "reconcile_root", busy)
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as told:
            await routes_ops.trigger_reconcile(root_id, background=False, db=db)
    assert told.value.status_code == 409


def _database_error(state: str | None) -> Exception:
    orig = Exception("x")
    orig.sqlstate = state
    return OperationalError("select 1", {}, orig)


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (OSError(errno.ENOSPC, "full"), pc_faults.WAIT),
        (ConnectionRefusedError(), pc_faults.WAIT),
        (_database_error("53100"), pc_faults.WAIT),  # disk full
        (_database_error("57P01"), pc_faults.WAIT),  # shutting down
        (_database_error(None), pc_faults.WAIT),  # the connection was lost
        (_database_error("54000"), None),  # too much for the database: the file's own doing
        (MemoryError(), pc_faults.MEMORY),
        (ValueError("broken file"), None),
        (PermissionError(errno.EACCES, "held"), None),
    ],
)
def test_whose_fault_a_failure_is(exc: Exception, kind: str | None) -> None:
    assert pc_faults.cause(exc) == kind


@pytest.mark.parametrize(
    ("exc", "ends"),
    [
        (OSError(errno.ENOSPC, "full"), ["NEW"] * 4),
        (MemoryError(), ["NEW", "NEW", "ERROR"]),
        (ValueError("broken"), ["ERROR"]),
    ],
)
async def test_a_file_fails_only_when_it_is_at_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception, ends: list[str]
) -> None:
    (tmp_path / "a.txt").write_text("garden")
    await _scan(await _add_root(tmp_path))
    counts: dict[str, int] = {}

    class Redis(_WorkerRedis):
        async def incr(self, key: str) -> int:
            counts[key] = counts.get(key, 0) + 1
            return counts[key]

        async def expire(self, key: str, seconds: int) -> None:
            pass

        async def delete(self, key: str) -> None:
            counts.pop(key, None)

    async def broken(*args, **kwargs):
        raise exc

    monkeypatch.setattr(arq_worker, "_picture_hash", broken)
    redis = Redis()
    for expected in ends:
        await arq_worker.read_new_files_job({"redis": redis})
        assert (await _asset(tmp_path / "a.txt")).status.value == expected


async def test_files_failed_by_the_computers_trouble_are_read_again_once(tmp_path: Path) -> None:
    for name in ("full.txt", "silent.txt", "broken.txt"):
        (tmp_path / name).write_text("garden " + name)
    await _scan(await _add_root(tmp_path))
    async with AsyncSessionLocal() as db:
        for asset in (await db.scalars(select(Asset))).all():
            asset.status = AssetStatus.ERROR
            said = {"full.txt": "No space left on device", "broken.txt": "bad zip file"}
            if asset.filename in said:  # silent.txt has no alert: none could be saved
                db.add(
                    SystemIncident(
                        service="worker",
                        severity=IncidentSeverity.ERROR,
                        error_code="ARQ_MAX_RETRIES",
                        message=said[asset.filename],
                        context={"asset_id": str(asset.id)},
                    )
                )
        await db.commit()

    assert await arq_worker.read_pc_fault_errors_again() == 2
    assert (await _asset(tmp_path / "broken.txt")).status == AssetStatus.ERROR
    assert (await _asset(tmp_path / "full.txt")).status == AssetStatus.NEW
    assert await arq_worker.read_pc_fault_errors_again() == 0  # once


async def test_scan_now_says_in_words_that_the_database_is_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_id = await _add_root(tmp_path)

    async def silent(db, root):
        raise ConnectionRefusedError()

    monkeypatch.setattr(routes_ops, "reconcile_root", silent)
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as told:
            await routes_ops.trigger_reconcile(root_id, background=False, db=db)
    assert (told.value.status_code, told.value.detail) == (503, routes_ops.DATABASE_SILENT)
