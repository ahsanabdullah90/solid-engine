# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""Jobs of a worker that was killed run again at once, and never while another worker lives."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from arq.connections import ArqRedis
from arq.constants import in_progress_key_prefix, retry_key_prefix
from sqlalchemy import select
from test_cloud_outbound import database, needs_db  # noqa: F401

from app.db.models_incidents import SystemIncident
from app.db.session import AsyncSessionLocal
from app.services import job_queue
from app.workers import arq_worker
from app.workers.only_worker import OnlyWorker, free_dead_jobs

BACKEND = Path(__file__).resolve().parents[1]

# A real worker of its own queue. Its job says it began, then stays in the middle for ever the
# first time, and ends the second time.
WORKER = """
import asyncio, sys
from pathlib import Path
from arq.worker import Worker, func
from app import event_loop
from app.services import job_queue

log = Path(sys.argv[2])

async def long_job(ctx):
    with log.open("a") as out:
        out.write("began\\n")
    if log.read_text().count("began") == 1:
        await asyncio.sleep(3600)

async def main():
    worker = Worker(
        functions=[func(long_job, name="long_job")],
        redis_settings=job_queue.redis_settings(),
        queue_name=sys.argv[1],
        job_timeout=3600,
        burst=sys.argv[3] == "burst",
    )
    await worker.async_run()
    await worker.close()

asyncio.run(main())
"""


async def _until(true: Any) -> None:
    for _ in range(600):
        if true():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("it did not happen within a minute")


@needs_db
async def test_the_job_of_a_killed_worker_runs_again_once_and_only_when_nobody_lives(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = f"test:cut:{uuid.uuid4().hex}"
    log, script = tmp_path / "log.txt", tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    pool: ArqRedis = await job_queue.connect()
    pool.default_queue_name = queue
    job_id = f"cut-{uuid.uuid4().hex}"

    def start(mode: str) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, str(script), queue, str(log), mode],
            cwd=BACKEND,
            env={**__import__("os").environ, "PYTHONPATH": str(BACKEND)},
        )

    first = None
    try:
        await pool.enqueue_job("long_job", _job_id=job_id, _queue_name=queue)
        first = start("run")
        await _until(lambda: log.exists() and "began" in log.read_text())
        first.kill()  # no chance to tidy up
        first.wait(30)
        assert await pool.exists(in_progress_key_prefix + job_id)

        living = OnlyWorker(queue)  # stands for a second worker that is still alive
        assert await living.take()
        monkeypatch.setattr("app.workers.only_worker.LOCK_WAIT_SECONDS", 1.0)
        monkeypatch.setattr("app.workers.only_worker.LOOK_SECONDS", 0.2)
        ctx: dict = {"redis": pool}
        await arq_worker._take_over_cut_jobs(ctx)
        assert await pool.exists(in_progress_key_prefix + job_id)  # its jobs are left alone
        await living.close()  # gone a little later: the same worker frees them then
        for _ in range(100):
            if not await pool.exists(in_progress_key_prefix + job_id):
                break
            await asyncio.sleep(0.1)
        assert not await pool.exists(in_progress_key_prefix + job_id)
        assert not await OnlyWorker(queue).take(wait=0)  # held as long as the worker lives
        await ctx["only_worker"].close()

        second = start("burst")
        assert second.wait(60) == 0
        assert log.read_text().count("began") == 2
        assert await pool.zcard(queue) == 0
    finally:
        if first and first.poll() is None:
            first.kill()
        await pool.delete(queue, in_progress_key_prefix + job_id)
        await pool.aclose()


@needs_db
async def test_a_job_that_stopped_the_worker_each_time_is_shown(database: Any) -> None:
    queue = f"test:cut:{uuid.uuid4().hex}"
    pool: ArqRedis = await job_queue.connect()
    pool.default_queue_name = queue
    job_id = f"cut-{uuid.uuid4().hex}"
    try:
        await pool.enqueue_job("reconcile_root_job", "x", _job_id=job_id, _queue_name=queue)
        await pool.psetex(in_progress_key_prefix + job_id, 60_000, b"1")
        await pool.set(retry_key_prefix + job_id, 3)
        seen = await job_queue.marked_running(pool)
        await pool.set(retry_key_prefix + job_id, 4)  # started since: not the mark that was seen
        assert await free_dead_jobs(pool, seen, max_tries=3) == []
        await pool.set(retry_key_prefix + job_id, 3)
        assert await free_dead_jobs(pool, seen, max_tries=3) == [("reconcile_root_job", ("x",))]

        await pool.psetex(in_progress_key_prefix + job_id, 60_000, b"1")
        ctx: dict = {"redis": pool}
        await arq_worker._take_over_cut_jobs(ctx)
        await ctx["only_worker"].close()
        async with AsyncSessionLocal() as db:
            said = (await db.scalars(select(SystemIncident.message))).all()
        assert any("stopped the background worker 3 times" in message for message in said)
    finally:
        await pool.delete(
            queue, "arq:job:" + job_id, retry_key_prefix + job_id, in_progress_key_prefix + job_id
        )
        await pool.aclose()
