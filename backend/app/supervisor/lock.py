"""One supervisor per app folder: a lock the operating system frees when its holder ends."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.paths import RUNTIME_DIR

if sys.platform == "win32":
    import msvcrt

    def _take(handle: int) -> None:
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _take(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


class InstanceLock:
    """Held from ``acquire()`` until ``release()`` or the end of the process, however it ends.

    The file stays where it is: its being there says nothing, only the lock on it does.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: int | None = None

    def acquire(self) -> bool:
        """False when another process holds it."""
        if self._handle is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(self.path, os.O_RDWR | os.O_CREAT)  # programs started do not get it
        try:
            _take(handle)
        except OSError:
            os.close(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is not None:
            os.close(self._handle)
            self._handle = None


def app_lock() -> InstanceLock:
    """The lock of this app folder's data."""
    return InstanceLock(RUNTIME_DIR / "supervisor.lock")
