"""The intake folder: a watched folder that new files and scans are dropped into.

It is private, and nothing in it is filed or moved without a yes. This module answers two
questions about it: may this folder be one, and has a file in it finished arriving.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from pathlib import Path

from app.services.hashing import openable_path

SETTLE_SECONDS = 30.0
# How much later a file is asked again each time, as a multiple of SETTLE_SECONDS.
RETRY_STEPS = (1, 2, 4, 10)
# Stored as the text source of a file that is not read because it has not finished arriving.
SOURCE_ARRIVING = "arriving"
_TRIES: dict[str, int] = {}
# What was last seen of each file still arriving: (size, change time, since when unchanged).
_SEEN: dict[str, tuple[int, int, float]] = {}


def settled(path: str | Path, *, now: float | None = None) -> bool:
    """True when size and change time stayed the same for SETTLE_SECONDS and the file opens.

    A scanner or a copy may set an old change time, and Windows locks a file while it is
    written, so both the watching over time and the opening are needed.
    """
    now = time.monotonic() if now is None else now
    key = str(path)
    try:
        target = openable_path(path)
        stat = target.stat()
        with target.open("rb") as handle:
            handle.read(1)
    except OSError:  # gone, or held by whatever writes it: waiting, not a fault
        _SEEN.pop(key, None)
        return False
    size, changed = stat.st_size, stat.st_mtime_ns
    seen = _SEEN.get(key)
    if seen is None or seen[:2] != (size, changed):
        _SEEN[key] = (size, changed, now)
        return False
    if now - seen[2] < SETTLE_SECONDS:
        return False
    _SEEN.pop(key)
    _TRIES.pop(key, None)
    return True


def retry_delay(path: str | Path) -> float:
    """Seconds until a file that has not arrived is asked again: 30 s, 1, 2, then 5 minutes."""
    tries = _TRIES.get(str(path), 0)
    _TRIES[str(path)] = tries + 1
    return SETTLE_SECONDS * RETRY_STEPS[min(tries, len(RETRY_STEPS) - 1)]


def overlaps(folder: Path, others: Iterable[str]) -> str | None:
    """The first of `others` that holds `folder` or lies inside it."""
    own = folder.resolve()
    for other in others:
        there = Path(other).resolve()
        if own == there or own.is_relative_to(there) or there.is_relative_to(own):
            return other
    return None
