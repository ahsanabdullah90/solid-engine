"""Whether a failure is the computer's doing rather than the file's.

A file is marked failed only when it is at fault. A full disk or a database that does not answer
says nothing about the file, so it waits and is read later. Running out of memory may be either,
so a file gets three tries.
"""

from __future__ import annotations

import errno

from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

# PostgreSQL's error classes: connection, no resources (disk, memory, connections), the server
# shutting down, a system error. XX000 is what a full disk can look like while it starts.
_DATABASE_STATES = ("08", "53", "57P", "58", "XX000")
_DISK = {errno.ENOSPC, errno.EDQUOT}
_WINDOWS_DISK_FULL = 112

WAIT = "wait"  # not the file: read it later, as often as it takes
MEMORY = "memory"  # perhaps the file: read it later, three times at most


def cause(exc: BaseException) -> str | None:
    """WAIT, MEMORY, or None when the file itself is at fault."""
    if isinstance(exc, MemoryError):
        return MEMORY
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOMEM:
            return MEMORY
        if exc.errno in _DISK or getattr(exc, "winerror", None) == _WINDOWS_DISK_FULL:
            return WAIT
    if isinstance(exc, DBAPIError):
        # The database's own code says why. Without one, the connection was lost.
        state = str(getattr(exc.orig, "sqlstate", "") or "")
        if state:
            return WAIT if state.startswith(_DATABASE_STATES) else None
        return WAIT if isinstance(exc, (InterfaceError, OperationalError)) else None
    if isinstance(exc, (ConnectionError, RedisConnectionError)):
        return WAIT
    if type(exc).__module__.startswith("psycopg") and type(exc).__name__ == "OperationalError":
        return WAIT
    return None
