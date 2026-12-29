"""Run one part of the app the way the supervisor does: ``python -m app.run_part <part>``.

The part is asked to stop by the end of its input, and it says in its status file that it is
alive and what it is finishing. A stop waits for what it is finishing: in the API a request
that changes something, in the worker a backup. The worker's other jobs may be cut off after
the usual 20 seconds and run again.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import functools
import os
import signal
import sys
import threading
from collections.abc import Callable

from app import part_status
from app.supervisor.core import FINISHING_WAIT


def when_input_ends(then: Callable[[], None]) -> None:
    """Call ``then``, from another thread, once the input ends.

    The pipe is moved off the standard input: on Windows a library that looks at that handle
    while a read waits on it would hang, and a program started from here would share it.
    """
    kept = os.dup(sys.stdin.fileno())  # not passed on to programs started from here
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, sys.stdin.fileno())
    os.close(nothing)

    def wait() -> None:
        while os.read(kept, 4096):
            pass
        then()

    threading.Thread(target=wait, name="stop-signal", daemon=True).start()


# What a stop says the API is finishing, by the request's path.
CHANGES = (
    ("/api/vault", "a vault operation"),
    ("/api/cloud", "a cloud transfer"),
    ("/api/quarantine", "removing files from the quarantine"),
)
# Requests that change nothing although they are sent as if they did: no stop waits for them.
CHANGES_NOTHING = ("/api/folders/pick",)  # only a window the person has open


class SaysWhatItIsFinishing:
    """While a request that changes something is under way, a stop waits for it and names it.

    Every move, seal, purge and upload the app makes on request is such a request.
    """

    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path in CHANGES_NOTHING:
            await self.app(scope, receive, send)
            return
        doing = next((say for start, say in CHANGES if path.startswith(start)), None)
        with part_status.busy(doing or "a change to your files"):
            await self.app(scope, receive, send)


def refuse_a_copy_that_may_not_run(*, works_on_its_own: bool) -> None:
    """A copy of the app that was moved runs nothing; until a move is accepted, the parts that
    work on their own (worker, watcher) do not run either."""
    from app import move_state

    reason = move_state.clone_refusal() or (
        move_state.unfinished_move() if works_on_its_own else None
    )
    if reason:
        raise SystemExit(reason)  # scripts/run_app.py hands the words to the supervisor


def run_api(port: int, app: str = "app.main:app") -> int:
    import uvicorn
    from uvicorn.importer import import_from_string

    from app import log_lines
    from app.event_loop import UVICORN_LOOP

    refuse_a_copy_that_may_not_run(works_on_its_own=False)
    log_lines.set_up("api")  # before the app is imported: an error there is written this way too
    config = uvicorn.Config(
        SaysWhatItIsFinishing(import_from_string(app)),
        host="127.0.0.1",
        port=port,
        loop=UVICORN_LOOP,
        log_config=None,  # the app's own format, set up below
    )
    server = uvicorn.Server(config)
    part_status.begin("api")

    def stop() -> None:
        part_status.ask_stop()  # a list of moves stops after the file it is on
        server.should_exit = True  # requests under way are finished before it leaves

    when_input_ends(stop)
    server.run()
    return 0 if server.started else 3


# The jobs a stop waits for, by their function's name. Any other may be cut off after the
# worker's usual 20 seconds; arq runs it again.
FINISHED_JOBS = {"run_backup_schedules_job": "a backup"}


def said_while_running(settings: type) -> dict[str, list]:
    """The worker's jobs and timed jobs, with those a stop waits for saying so while they run."""

    def saying(job: Callable, what: str) -> Callable:
        @functools.wraps(job)  # arq knows a job by its name
        async def run(*args: object, **kwargs: object) -> object:
            with part_status.busy(what):
                return await job(*args, **kwargs)

        return run

    def wrap(job: Callable) -> Callable:
        what = FINISHED_JOBS.get(getattr(job, "__name__", ""))
        return saying(job, what) if what else job

    return {
        "functions": [wrap(job) for job in settings.functions],  # type: ignore[attr-defined]
        "cron_jobs": [
            dataclasses.replace(timed, coroutine=wrap(timed.coroutine))
            for timed in settings.cron_jobs  # type: ignore[attr-defined]
        ],
    }


def run_worker() -> int:
    refuse_a_copy_that_may_not_run(works_on_its_own=True)
    from arq.worker import create_worker

    from app import log_lines

    log_lines.set_up("worker")
    from app.workers.arq_worker import WorkerSettings  # also chooses the event loop

    async def work() -> None:
        worker = create_worker(
            WorkerSettings,  # type: ignore[arg-type]
            job_completion_wait=int(FINISHING_WAIT),  # no new job is taken while it waits
            **said_while_running(WorkerSettings),
        )
        loop = asyncio.get_running_loop()

        def stop() -> None:
            loop.call_soon_threadsafe(worker.handle_sig_wait_for_completion, signal.SIGTERM)

        when_input_ends(stop)
        beating = loop.create_task(part_status.beat())
        try:
            await worker.async_run()
        except asyncio.CancelledError:
            pass  # how the worker ends when it is asked to
        finally:
            beating.cancel()
            await worker.close()

    part_status.begin("worker")
    asyncio.run(work())
    return 0


def run_watcher() -> int:
    refuse_a_copy_that_may_not_run(works_on_its_own=True)
    from app import log_lines

    log_lines.set_up("watcher")
    from app.watcher.daemon import run_watcher_daemon

    async def watch() -> None:
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()

        def stop() -> None:
            loop.call_soon_threadsafe(stopped.set)

        when_input_ends(stop)
        beating = loop.create_task(part_status.beat())
        try:
            await run_watcher_daemon(stopped)
        finally:
            beating.cancel()

    part_status.begin("watcher")
    asyncio.run(watch())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.run_part", description=__doc__)
    parser.add_argument("part", choices=("api", "worker", "watcher"))
    parser.add_argument("--port", type=int, help="the API's port")
    wanted = parser.parse_args(argv)
    if wanted.part == "api":
        if not wanted.port:
            parser.error("the API needs --port")
        return run_api(wanted.port)
    return run_worker() if wanted.part == "worker" else run_watcher()


if __name__ == "__main__":
    sys.exit(main())
