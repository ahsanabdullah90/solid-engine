"""Background jobs finish what they start (safety rule 7 and the queue)."""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.modules.backups import schedules
from app.services.workload import stop_asked
from app.watcher import daemon
from app.workers import arq_worker, gpu_service


class Redis:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def get(self, key: str) -> int | None:
        return self.values.get(key)

    async def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def decr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) - 1
        return self.values[key]

    async def expire(self, key: str, _seconds: int) -> None:
        return None

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)


async def test_a_file_cut_by_the_time_limit_counts_as_a_try() -> None:
    redis, asset_id = Redis(), uuid.uuid4()
    ctx = {"redis": redis}
    assert await arq_worker._reading_never_ends(ctx, asset_id) is False

    async def slow() -> None:
        await asyncio.sleep(60)

    with pytest.raises(TimeoutError):  # as the job's own time limit does
        await asyncio.wait_for(arq_worker._counted(ctx, asset_id, slow), 0.05)
    assert redis.values[arq_worker.BEGUN_KEY.format(asset_id)] == 1
    other = uuid.uuid4()
    assert await arq_worker._tried_last(ctx, [asset_id, other]) == [other, asset_id]


async def test_a_stop_of_the_app_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    redis, asset_id = Redis(), uuid.uuid4()
    ctx = {"redis": redis}
    stopping = asyncio.Event()
    monkeypatch.setattr(arq_worker, "stop_asked", stopping)
    await arq_worker._reading_never_ends(ctx, asset_id)

    async def cut() -> None:
        stopping.set()
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await arq_worker._counted(ctx, asset_id, cut)
    assert redis.values[arq_worker.BEGUN_KEY.format(asset_id)] == 0
    assert stop_asked.is_set() is False


async def test_a_cancelled_heavy_job_returns_only_when_its_thread_has_ended() -> None:
    go_on, ended = threading.Event(), threading.Event()
    lock = asyncio.Lock()

    def model_at_work() -> str:
        go_on.wait(10)
        ended.set()
        return "text"

    async def job() -> None:
        async with lock:
            await gpu_service._to_the_end(model_at_work)

    running = asyncio.create_task(job())
    await asyncio.sleep(0.05)
    running.cancel()
    await asyncio.sleep(0.05)
    running.cancel()  # a second one must not get through either
    await asyncio.sleep(0.05)
    assert lock.locked() and not ended.is_set()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert ended.is_set() and not lock.locked()


async def test_a_backup_cut_off_runs_its_slot_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A power cut leaves the schedule as running: the slot is not done."""
    now = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    sched = SimpleNamespace(
        name="nightly",
        kind="DB",
        enabled=True,
        cadence="DAILY",
        hour=1,
        minute=0,
        weekday=None,
        created_at=now - timedelta(days=30),
        last_run_at=None,
        last_status=None,
    )
    seen: list[str | None] = []
    calls = 0

    class Db:
        async def scalars(self, _statement: object) -> SimpleNamespace:
            return SimpleNamespace(all=lambda: [sched])

        async def commit(self) -> None:
            return None

    async def backup(_db: object, _kind: object) -> dict[str, str]:
        nonlocal calls
        calls += 1
        seen.append(sched.last_status)
        if calls == 1:
            raise KeyboardInterrupt  # the computer goes off in the middle
        return {"status": "ok"}

    async def nothing(*_a: object, **_k: object) -> None:
        return None

    async def none_running() -> bool:
        return False

    monkeypatch.setattr(schedules, "backup_running", none_running)
    monkeypatch.setattr(schedules, "check_guard", nothing)
    monkeypatch.setattr(schedules, "run_backup_kind", backup)
    monkeypatch.setattr(schedules, "note_outcome", nothing)
    monkeypatch.setattr(schedules, "publish_event", nothing)
    with pytest.raises(KeyboardInterrupt):
        await schedules.run_due_schedules(Db(), now)
    assert sched.last_status == schedules.RUNNING
    ran = await schedules.run_due_schedules(Db(), now + timedelta(minutes=5))
    assert ran == [{"schedule": "nightly", "status": "ok"}] and sched.last_status == "ok"
    assert seen == [schedules.RUNNING, schedules.RUNNING]


@pytest.mark.parametrize(
    ("closing", "status", "ran_at_kept"), [(False, "failed", True), (True, None, False)]
)
async def test_a_backup_cancelled_is_failed_unless_the_app_is_closing(
    monkeypatch: pytest.MonkeyPatch, closing: bool, status: str | None, ran_at_kept: bool
) -> None:
    """Its own time limit must not start it again every five minutes."""
    now = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    sched = SimpleNamespace(
        name="nightly",
        kind="DB",
        enabled=True,
        cadence="DAILY",
        hour=1,
        minute=0,
        weekday=None,
        created_at=now - timedelta(days=30),
        last_run_at=None,
        last_status=None,
    )
    told: list[str] = []

    class Db:
        async def scalars(self, _statement: object) -> SimpleNamespace:
            return SimpleNamespace(all=lambda: [sched])

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

        async def refresh(self, _row: object) -> None:
            return None

    async def backup(_db: object, _kind: object) -> dict[str, str]:
        raise asyncio.CancelledError

    async def outcome(_db: object, _sched: object, how: str) -> None:
        told.append(how)

    async def nothing(*_a: object, **_k: object) -> None:
        return None

    async def none_running() -> bool:
        return False

    monkeypatch.setattr(schedules, "backup_running", none_running)
    monkeypatch.setattr(schedules, "check_guard", nothing)
    monkeypatch.setattr(schedules, "run_backup_kind", backup)
    monkeypatch.setattr(schedules, "note_outcome", outcome)
    monkeypatch.setattr(schedules.long_run, "closing", lambda: closing)
    with pytest.raises(asyncio.CancelledError):
        await schedules.run_due_schedules(Db(), now)
    assert sched.last_status == status
    assert (sched.last_run_at == now) is ran_at_kept
    assert told == ([] if closing else ["failed"])


async def test_the_nightly_scan_goes_on_where_it_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    old = datetime(2020, 1, 1, tzinfo=UTC)
    roots = [
        SimpleNamespace(id=uuid.uuid4(), name=name, last_reconciled_at=old + timedelta(days=days))
        for name, days in (("newer", 2), ("oldest", 0), ("middle", 1))
    ]
    scanned: list[str] = []

    class Db:
        async def __aenter__(self) -> Db:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def scalars(self, _statement: object) -> SimpleNamespace:
            return SimpleNamespace(all=lambda: roots)

        async def get(self, _model: object, key: uuid.UUID) -> SimpleNamespace:
            return next(r for r in roots if r.id == key)

    async def scan(_db: object, root: SimpleNamespace) -> dict[str, int]:
        scanned.append(root.name)
        if root.name == "middle" and scanned.count("middle") == 1:
            raise OSError("drive gone")
        return {}

    async def settings(_db: object) -> SimpleNamespace:
        return SimpleNamespace(paused=False)

    class Marks(Redis):
        async def set(self, key: str, value: str) -> None:
            self.values[key] = value  # type: ignore[assignment]

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", Db)
    monkeypatch.setattr(arq_worker, "reconcile_root", scan)
    monkeypatch.setattr(arq_worker, "load_settings", settings)
    ran = "solid_engine:daily_ran:reconcile_all_roots_job"
    ctx = {"redis": Marks()}

    await arq_worker.reconcile_all_roots_job(ctx)
    assert scanned == ["oldest", "middle", "newer"]
    assert ran not in ctx["redis"].values  # one folder was left
    await arq_worker.reconcile_all_roots_job(ctx)
    assert scanned[3:] == ["middle"] and ran in ctx["redis"].values


async def test_a_change_that_cannot_be_queued_stays_on_the_list() -> None:
    queued: list[tuple[str, str, str]] = []
    up = False

    class Queue:
        async def enqueue_job(self, job: str, root_id: str, path: str) -> None:
            if not up:
                raise ConnectionError("the queue does not answer")
            queued.append((job, root_id, path))

    pending = {("r", "a.txt"): ("upsert", 0.0)}
    cooldowns = daemon.FailureCooldownTracker()
    now = daemon.DEBOUNCE_SECONDS + 1
    await daemon._queue_ready(Queue(), pending, cooldowns, now)
    assert list(pending) == [("r", "a.txt")] and queued == []
    up = True
    await daemon._queue_ready(Queue(), pending, cooldowns, now + daemon.DEBOUNCE_SECONDS + 1)
    assert queued == [("ingest_file_job", "r", "a.txt")] and pending == {}
