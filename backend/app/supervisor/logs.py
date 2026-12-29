"""Log files that stay small: at a size a new file is started and a few old ones are kept."""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO

LIMIT = 10 * 1024 * 1024
KEEP = 5  # old files, named .1 (the newest) to .5


def roll_if_big(path: Path, coming: int = 0, *, limit: int = LIMIT, keep: int = KEEP) -> None:
    """Move a full log aside and shift the old ones. Nothing is dropped but the oldest.

    The full log is moved first, to a name of its own: one that someone holds open (Windows)
    cannot be moved, so nothing else is touched and it is written to further. An old one that
    is held leaves the moved log waiting under that name until the next time.
    """

    def old(number: int) -> Path:
        return path.with_name(f"{path.name}.{number}")

    aside = path.with_name(f"{path.name}.rolling")
    with contextlib.suppress(OSError):
        size = path.stat().st_size
        if not size or size + coming <= limit:
            return
        if not aside.exists():
            os.replace(path, aside)
        # Only as far as the first free number, so that trying again loses nothing more.
        free = next((n for n in range(1, keep + 1) if not old(n).exists()), keep)
        for number in range(free - 1, 0, -1):
            os.replace(old(number), old(number + 1))
        os.replace(aside, old(1))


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
            roll_if_big(self.path, len(data), limit=self._limit, keep=self._keep)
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
