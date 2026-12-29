"""The job queue (ARQ on Redis), behind one module. Nothing else opens a queue connection.

Callers keep their own fallbacks and messages: every function here raises when Redis is down.
Inside the worker, jobs still use the connection ARQ passes to them (`ctx["redis"]`).
"""

from __future__ import annotations

from typing import Any

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.constants import result_key_prefix
from arq.jobs import Job

from app.config import settings


def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(settings.redis_url)


async def connect() -> ArqRedis:
    """A connection the caller keeps and closes with `aclose()`."""
    return await create_pool(redis_settings())


async def enqueue(job: str, *args: str) -> str | None:
    """Open a connection, queue one job, close. Returns the job id, or None if ARQ gave none."""
    pool = await connect()
    try:
        queued = await pool.enqueue_job(job, *args)
        return queued.job_id if queued else None
    finally:
        await pool.aclose()


async def snapshot(
    pool: ArqRedis, functions: set[str]
) -> tuple[list[Any], list[tuple[str, Any]], list[Any]]:
    """Queued jobs, running (job id, job) pairs and finished results for these job functions.

    A job can expire or finish while the list is read: it is left out, not an error for the
    whole list. ARQ's ``queued_jobs`` and ``all_job_results`` raise instead.
    """
    queued = []
    for entry, _ in await pool.zrange(pool.default_queue_name, start=0, end=-1, withscores=True):
        job_id = _text(entry)
        job = await Job(job_id, pool).info()
        if job and job.function in functions:
            job.job_id = job_id
            queued.append(job)

    running: list[tuple[str, Any]] = []
    for key in await pool.keys("arq:in-progress:*"):
        job_id = _text(key).split(":", 2)[-1]
        info = await Job(job_id, pool).info()
        if info and info.function in functions:
            running.append((job_id, info))

    finished = []
    for key in await pool.keys(result_key_prefix + "*"):
        job_id = _text(key)[len(result_key_prefix) :]
        result = await Job(job_id, pool).result_info()
        if result and result.function in functions:
            result.job_id = job_id
            finished.append(result)
    return queued, running, finished


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value
