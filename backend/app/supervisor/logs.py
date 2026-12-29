"""Log files that stay small: a new file is started each day and at a size, old ones are kept
for two weeks."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

LIMIT = 10 * 1024 * 1024
KEEP = 20  # old files at most, named .1 (the newest) upwards: a day each, or a full one
DAYS = 14  # an old file is kept this long after its last line


def roll_if_due(path: Path, coming: int = 0, *, limit: int = LIMIT, keep: int = KEEP) -> None:
    """Move aside a log that is full or was last written on an earlier day, and shift the old
    ones. Nothing is dropped but the oldest and what is older than DAYS.

    The full log is moved first, to a name of its own: one that someone holds open (Windows)
    cannot be moved, so nothing else is touched and it is written to further. An old one that
    is held leaves the moved log waiting under that name until the next time.
    """

    def old(number: int) -> Path:
        return path.with_name(f"{path.name}.{number}")

    aside = path.with_name(f"{path.name}.rolling")
    with contextlib.suppress(OSError):
        found = path.stat()
        today = time.localtime()[:3]
        if not found.st_size or (
            found.st_size + coming <= limit and time.localtime(found.st_mtime)[:3] == today
        ):
            return
        if not aside.exists():
            os.replace(path, aside)
        # Only as far as the first free number, so that trying again loses nothing more.
        free = next((n for n in range(1, keep + 1) if not old(n).exists()), keep)
        for number in range(free - 1, 0, -1):
            os.replace(old(number), old(number + 1))
        os.replace(aside, old(1))
        too_old = time.time() - DAYS * 86400
        for number in range(1, keep + 1):
            with contextlib.suppress(OSError):
                if old(number).stat().st_mtime < too_old:
                    old(number).unlink()  # the app's own log, nothing of the person's


class Log:
    """One log file. It is opened for each write, so a person can copy or remove it at any time."""

    def __init__(self, path: Path, *, limit: int = LIMIT, keep: int = KEEP) -> None:
        self.path = path
        self._limit, self._keep = limit, keep
        self._lock = threading.Lock()

    def write(self, data: bytes) -> None:
        """A full disk loses the text and nothing else: a program's output is still read."""
        with self._lock, contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            roll_if_due(self.path, len(data), limit=self._limit, keep=self._keep)
            with self.path.open("ab") as out:
                out.write(data)


def read_into(stream: IO[bytes], keep: Callable[[bytes], None]) -> threading.Thread:
    """Hand on a program's output until it ends, from a thread of its own."""

    def run() -> None:
        with stream, contextlib.suppress(OSError, ValueError):
            while chunk := stream.read1(65536):  # type: ignore[attr-defined]
                keep(chunk)

    thread = threading.Thread(target=run, name="log", daemon=True)
    thread.start()
    return thread
