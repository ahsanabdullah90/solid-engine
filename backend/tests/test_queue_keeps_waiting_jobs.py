"""A queued job survives a PC that was off for days. Uses a real Redis; skipped without one."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from arq import Worker
from arq.connections import ArqRedis
from arq.constants import job_key_prefix

from app.services import job_queue
from app.workers import arq_worker

DAY_MS = 24 * 60 * 60 * 1000
ran: list[str] = []


async def probe(ctx: dict, note: str) -> None:
    ran.append(note)
    if note == "first":  # a job the worker queues itself, as after a pause
        await ctx["redis"].enqueue_job(
            "probe", "second", _defer_by=3600, _queue_name=ctx["queue"], _job_id=ctx["next"]
        )


@pytest.fixture
async def queue() -> AsyncIterator[tuple[ArqRedis, str]]:
    pool = await job_queue.connect() if await _redis_answers() else None
    if pool is None:
        pytest.skip("No Redis server answers on REDIS_URL.")
    name = f"test:queue:{uuid.uuid4().hex}"  # never the app's own queue
    ran.clear()
    yield pool, name
    await pool.delete(name)
    await pool.aclose()


async def _redis_answers() -> bool:
    settings = job_queue.redis_settings()
    settings.conn_retries = 0
    try:
        from arq import create_pool

        pool = await create_pool(settings)
    except Exception:
        return False
    await pool.aclose()
    return True


async def _days_pass(pool: ArqRedis, name: str, job_id: str, days: int) -> None:
    """Move a queued job into the past, as if the PC had been off: less time left, due earlier."""
    key = job_key_prefix + job_id
    left = await pool.pttl(key) - days * DAY_MS
    if left > 0:
        await pool.pexpire(key, left)
    else:
        await pool.delete(key)  # what Redis would have done by now
    await pool.zincrby(name, -days * DAY_MS, job_id)


async def _run_worker(name: str, next_id: str) -> None:
    worker = Worker(
        functions=[probe],
        redis_settings=job_queue.redis_settings(),
        queue_name=name,
        burst=True,
        max_burst_jobs=1,
        handle_signals=False,
        poll_delay=0.05,
        keep_result=0,
        expires_extra_ms=arq_worker.WorkerSettings.expires_extra_ms,
        ctx={"queue": name, "next": next_id},
    )
    try:
        await worker.main()
    finally:
        await worker.close()


async def test_a_job_due_days_ago_still_runs(queue: tuple[ArqRedis, str]) -> None:
    pool, name = queue
    job = await pool.enqueue_job("probe", "first", _queue_name=name)
    assert job is not None
    await _days_pass(pool, name, job.job_id, 10)
    score = await pool.zscore(name, job.job_id)
    assert score < (datetime.now(UTC) - timedelta(days=9)).timestamp() * 1000

    next_id = f"test-{uuid.uuid4().hex}"
    await _run_worker(name, next_id)

    assert ran == ["first"]
    # The job the worker queued itself may wait just as long.
    assert await pool.pttl(job_key_prefix + next_id) > 30 * DAY_MS
    await pool.delete(job_key_prefix + next_id)
