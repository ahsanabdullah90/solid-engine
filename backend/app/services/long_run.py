"""Runs a backup tool that may take hours: it can be stopped, and is when it stops moving.

`stop_all` is called when the app is asked to close, from any thread.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import psutil

LIMIT_SECONDS = 12 * 3600  # the most one tool may run
STALL_SECONDS = 30 * 60  # no progress for this long: it hangs
GENTLE_SECONDS = 10  # to leave by itself before it is closed by force
# Read and written by the tool since the last look for it to count as moving. Above what a tool
# that only repeats an error message writes.
WORK_BYTES = 64 * 1024

_running: set[subprocess.Popen[str]] = set()
_closing = threading.Event()
_guard = threading.Lock()


class Ended(subprocess.SubprocessError):
    """The tool was ended before it finished. The message is for the person."""


CLOSING = (
    "Stopped because the app was closing. The next backup starts again and reuses part of what "
    "was already stored."
)
STALLED = "Stopped: it made no progress for {minutes} minutes."
TOO_LONG = "Stopped: it ran longer than {hours} hours."


def closing() -> bool:
    return _closing.is_set()


def stop_all() -> None:
    """End every tool that runs now and start no other: the app is closing."""
    _closing.set()
    with _guard:
        for process in _running:
            process.terminate()


def _end(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(GENTLE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(GENTLE_SECONDS)
        except subprocess.TimeoutExpired:
            pass  # held by a drive that does not answer: it goes when the drive does


def _bytes_moved(pid: int) -> int | None:
    """What a process has read and written so far; None where the system does not say."""
    try:
        counters = psutil.Process(pid).io_counters()
    except (psutil.Error, AttributeError, OSError):
        return None
    read = getattr(counters, "read_chars", counters.read_bytes)
    written = getattr(counters, "write_chars", counters.write_bytes)
    return int(read + written + getattr(counters, "other_bytes", 0))  # Windows: the network


def run(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    on_line: Callable[[str], object] | None = None,
    stall: float | None = None,
    limit: float = LIMIT_SECONDS,
    poll: float = 0.5,
    encoding: str | None = None,
    watch_bytes: bool = False,
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run` with captured text, for a long job.

    `on_line` sees each line of output as it comes. It returns a mark of how far the tool is, or
    None for a line that says nothing about that; `stall` seconds without a new mark end it. A
    line it returns a mark for is not kept. With `watch_bytes`, data the tool reads or writes
    counts too, for a tool whose lines only arrive when it ends.
    """
    if _closing.is_set():
        raise Ended(CLOSING)
    process = subprocess.Popen(
        list(command),
        env=None if env is None else dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding=encoding,  # None: this computer's own, as robocopy writes
        errors="replace",
    )
    out: list[str] = []
    err: list[str] = []
    moved: list[Any] = [time.monotonic(), None]  # when the mark last changed, and the mark

    def read_out() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            mark = on_line(line) if on_line else None
            if mark is None:
                out.append(line)
            elif mark != moved[1]:
                moved[:] = [time.monotonic(), mark]

    def read_err() -> None:
        assert process.stderr is not None
        err.extend(process.stderr)

    readers = [threading.Thread(target=read, daemon=True) for read in (read_out, read_err)]
    with _guard:
        _running.add(process)
    why = None
    try:
        for reader in readers:
            reader.start()
        started = time.monotonic()
        seen_bytes = 0
        while process.poll() is None:
            now = time.monotonic()
            if watch_bytes:
                total = _bytes_moved(process.pid)
                if total is None and on_line is None:
                    moved[0] = now  # it cannot be told whether it moves: only `limit` applies
                elif total is not None and total - seen_bytes >= WORK_BYTES:
                    moved[0], seen_bytes = now, total
            if _closing.is_set():
                why = CLOSING
            elif now - started > limit:
                why = TOO_LONG.format(hours=round(limit / 3600))
            elif stall is not None and now - moved[0] > stall:
                why = STALLED.format(minutes=round(stall / 60))
            if why:
                _end(process)
                break
            time.sleep(poll)
        for reader in readers:
            reader.join(GENTLE_SECONDS)
    finally:
        with _guard:
            _running.discard(process)
        if process.poll() is None:
            _end(process)
    if why is None and _closing.is_set() and process.returncode != 0:
        why = CLOSING
    if why:
        raise Ended(why)
    return subprocess.CompletedProcess(
        list(command), process.returncode, "".join(out), "".join(err)
    )
