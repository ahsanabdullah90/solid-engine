"""The job queue (ARQ on Redis), behind one module. Nothing else opens a queue connection.

Callers keep their own fallbacks and messages: every function here raises when Redis is down.
Inside the worker, jobs still use the connection ARQ passes to them (`ctx["redis"]`).
"""

from __future__ import annotations

from typing import Any, NamedTuple

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.constants import (
    in_progress_key_prefix,
    job_key_prefix,
    result_key_prefix,
    retry_key_prefix,
)
from arq.jobs import Job, deserialize_job

from app.config import settings

# How long a job may wait past its due time. ARQ's own default is one day, after which a PC
# that was off over a weekend has silently dropped what it had queued.
KEEP_WAITING_MS = 90 * 24 * 60 * 60 * 1000


def redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(settings.redis_url)


async def connect() -> ArqRedis:
    """A connection the caller keeps and closes with `aclose()`."""
    return await create_pool(redis_settings(), expires_extra_ms=KEEP_WAITING_MS)


async def enqueue(job: str, *args: str, job_id: str | None = None) -> str | None:
    """Open a connection, queue one job, close. Returns the job id, or None if ARQ gave none.

    With `job_id`, nothing is queued while a job of that id is waiting or running.
    """
    pool = await connect()
    try:
        once: dict[str, Any] = {"_job_id": job_id} if job_id else {}
        queued = await pool.enqueue_job(job, *args, **once)
        return queued.job_id if queued else None
    finally:
        await pool.aclose()


def owed_sort_id(asset_id: object) -> str:
    """One queued sort per file for a send that is owed, however often it is asked for."""
    return f"owed-sort:{asset_id}"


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


async def waiting_arguments(pool: ArqRedis, function: str) -> set[str]:
    """The first argument of every job of this function that is waiting or running."""
    entries = await pool.zrange(pool.default_queue_name, start=0, end=-1)
    keys = [job_key_prefix + _text(entry) for entry in entries]
    found: set[str] = set()
    for start in range(0, len(keys), 500):
        for raw in await pool.mget(keys[start : start + 500]):
            if raw is None:
                continue
            job = deserialize_job(raw, deserializer=pool.job_deserializer)
            if job.function == function and job.args:
                found.add(str(job.args[0]))
    return found


class Marked(NamedTuple):
    """A waiting job that carries the mark of a running one. While these five stay the same,
    nobody has started it since."""

    job_id: str
    begun: int  # how often it has started
    queued_at: Any
    function: str
    args: tuple[Any, ...]


async def marked_running(pool: ArqRedis) -> list[Marked]:
    """The marked jobs. ARQ starts no job while its mark stands."""
    found = []
    for entry in await pool.zrange(pool.default_queue_name, start=0, end=-1):
        job_id = _text(entry)
        if not await pool.exists(in_progress_key_prefix + job_id):
            continue
        raw = await pool.get(job_key_prefix + job_id)
        if raw is None:
            continue
        job = deserialize_job(raw, deserializer=pool.job_deserializer)
        begun = int(await pool.get(retry_key_prefix + job_id) or 0)
        found.append(Marked(job_id, begun, job.enqueue_time, job.function, job.args))
    return found


async def clear_running_mark(pool: ArqRedis, job_id: str) -> None:
    """Only for a job whose worker is gone: a mark taken from a live one runs the job twice."""
    await pool.delete(in_progress_key_prefix + job_id)


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value
