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
    """Move a full log aside. One that someone holds open stays, and is written to further."""
    with contextlib.suppress(OSError):
        size = path.stat().st_size
        if not size or size + coming <= limit:
            return
        for number in range(keep - 1, 0, -1):
            older = path.with_name(f"{path.name}.{number}")
            if older.exists():
                os.replace(older, path.with_name(f"{path.name}.{number + 1}"))
        os.replace(path, path.with_name(f"{path.name}.1"))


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
