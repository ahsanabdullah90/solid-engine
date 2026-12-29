"""What a running part of the app tells the supervisor: that it is alive, and what it is in the
middle of. It goes into one small file per part, and nothing is written unless the part was
started by ``app.run_part``.

A part is alive while its event loop turns, or while it says it is busy: a long file operation
can hold the loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

from app.paths import STATUS_DIR

BEAT_EVERY = 5.0
LOOP_SILENT_AFTER = 30.0

logger = logging.getLogger(__name__)


class _Saying:
    lock = threading.Lock()
    file: Path | None = None
    doing: ClassVar[list[str]] = []
    looped = 0.0
    stop = False


def begin(part: str) -> None:
    """Say from now on how this process, the part of that name, is doing."""
    _Saying.file = STATUS_DIR / f"{part}.json"
    loop_turned()

    def keep_saying() -> None:
        while True:
            if _Saying.doing or time.monotonic() - _Saying.looped < LOOP_SILENT_AFTER:
                _write()
            time.sleep(BEAT_EVERY)

    threading.Thread(target=keep_saying, name="part-status", daemon=True).start()


def is_part() -> bool:
    """Whether this process is a part the supervisor runs."""
    return _Saying.file is not None


def ask_stop() -> None:
    """The part was told to stop. Long work that has safe places to end at looks for this."""
    _Saying.stop = True


def stop_asked() -> bool:
    return _Saying.stop


def loop_turned() -> None:
    _Saying.looped = time.monotonic()


async def beat() -> None:
    """A task on the part's event loop, for as long as the part runs."""
    while True:
        loop_turned()
        await asyncio.sleep(BEAT_EVERY)


@contextlib.contextmanager
def busy(what: str) -> Iterator[None]:
    """While this lasts, a stop waits for it (up to two minutes) and names it."""
    with _Saying.lock:
        _Saying.doing.append(what)
    _write()
    try:
        yield
    finally:
        with _Saying.lock:
            _Saying.doing.remove(what)
        _write()


def _write() -> None:
    file = _Saying.file
    if file is None:
        return
    with _Saying.lock:
        said = {"at": time.time(), "finishing": _Saying.doing[-1] if _Saying.doing else None}
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            new = file.with_suffix(".new")
            new.write_text(json.dumps(said), encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(new, file)
                    break
                except PermissionError:  # Windows: it is being read at this moment
                    if attempt == 4:
                        raise
                    time.sleep(0.05)
        except OSError:
            logger.warning("Could not write %s", file.name, exc_info=True)
