"""The job queue (ARQ on Redis), behind one module. Nothing else opens a queue connection.

Callers keep their own fallbacks and messages: every function here raises when Redis is down.
Inside the worker, jobs still use the connection ARQ passes to them (`ctx["redis"]`).
"""

from __future__ import annotations

from typing import Any

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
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
    """Queued jobs, running (job id, job) pairs and finished results for these job functions."""
    queued = [j for j in await pool.queued_jobs() if j.function in functions]

    running: list[tuple[str, Any]] = []
    for key in await pool.keys("arq:in-progress:*"):
        job_id = (key.decode() if isinstance(key, bytes) else key).split(":", 2)[-1]
        info = await Job(job_id, pool).info()
        if info and info.function in functions:
            running.append((job_id, info))

    finished = [r for r in await pool.all_job_results() if r.function in functions]
    return queued, running, finished
