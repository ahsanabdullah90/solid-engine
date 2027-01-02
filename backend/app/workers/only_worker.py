"""Being the only background worker, and what that allows after one died.

ARQ marks a job while it runs and starts no job that is marked. A worker that is killed leaves
its marks behind, and they last as long as the longest job may (the backup: many hours). The next
worker may take them away, but only when it is certain no other one lives: a job must never run
twice at once. That certainty is a lock on a database connection of its own, which the database
gives back by itself when the process that holds it is gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.session import engine
from app.services import job_queue

logger = logging.getLogger("solid_engine.worker")

LOCK_WAIT_SECONDS = 15.0  # a killed worker's connection may take a moment to be noticed
LOOK_SECONDS = 20.0  # how often the lock is looked after, and taken again if it was lost


class OnlyWorker:
    """Holds the lock for as long as this worker lives."""

    def __init__(self, queue: str) -> None:
        self._key = func.hashtext(f"worker:{queue}")
        self._held: AsyncConnection | None = None
        self._looking: asyncio.Task | None = None

    async def take(self, wait: float | None = None) -> bool:
        """True when this worker holds the lock: no other worker of this queue lives."""
        end = asyncio.get_running_loop().time() + (LOCK_WAIT_SECONDS if wait is None else wait)
        while True:
            if await self._try():
                return True
            if asyncio.get_running_loop().time() >= end:
                return False
            await asyncio.sleep(0.5)

    async def _try(self) -> bool:
        connection = None
        try:
            connection = await engine.connect()
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            if await connection.scalar(select(func.pg_try_advisory_lock(self._key))):
                self._held = connection
                return True
        except Exception as exc:  # no database: nobody can be certain
            logger.warning("Could not ask for the worker's lock: %s", type(exc).__name__)
        if connection is not None:
            await _drop(connection)
        return False

    def keep(self, when_taken: Callable[[], Awaitable[None]] | None = None) -> None:
        """Look after the lock from now on. `when_taken` runs once if it was not ours at the
        start and is taken later."""
        self._looking = asyncio.create_task(self._look_after(when_taken))

    async def _look_after(self, when_taken: Callable[[], Awaitable[None]] | None) -> None:
        """A database restart gives the lock away: take it again, so a second worker sees us."""
        while True:
            await asyncio.sleep(LOOK_SECONDS)
            if self._held is not None:
                try:
                    await self._held.scalar(select(1))
                    continue
                except Exception:
                    await _drop(self._held)
                    self._held = None
            if await self._try() and when_taken is not None:
                then, when_taken = when_taken, None
                try:
                    await then()
                except Exception as exc:
                    logger.warning("Could not look for cut jobs: %s", type(exc).__name__)

    async def close(self) -> None:
        if self._looking is not None:
            self._looking.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._looking
        if self._held is not None:
            await _drop(self._held)
            self._held = None


async def _drop(connection: AsyncConnection) -> None:
    """Close the real connection, not only hand it back to the pool: the lock goes with it."""
    with contextlib.suppress(Exception):
        await connection.invalidate()
    with contextlib.suppress(Exception):
        await connection.close()


async def free_dead_jobs(redis: Any, seen: list[job_queue.Marked], max_tries: int) -> list[tuple]:
    """Take away the marks found before this worker started any job (`seen`), so cut jobs run
    again now. Call only while holding the lock. A job started since is left alone. Returns
    (function, arguments) of those that had begun `max_tries` times: ARQ ends them unrun."""
    given_up = []
    freed = 0
    for job in await job_queue.marked_running(redis):
        if job not in seen:
            continue
        await job_queue.clear_running_mark(redis, job.job_id)
        freed += 1
        if job.begun >= max_tries:
            given_up.append((job.function, job.args))
    if freed:
        logger.info("%s job(s) of a worker that stopped mid-way are free to run again.", freed)
    return given_up
