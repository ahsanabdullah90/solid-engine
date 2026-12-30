"""Whether an optional library is here, asked safely from several threads at once.

`importlib.invalidate_caches()` is not safe to run twice at the same time: the table of zip
importers can lose an entry twice and raise `KeyError`. Every call goes through here.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import threading

logger = logging.getLogger("solid_engine.library_check")

_lock = threading.RLock()  # finding a library can add an add-on folder, which looks again


def look_again() -> None:
    """Forget what was found before: call after an install. Never raises `KeyError`."""
    with _lock:
        try:
            importlib.invalidate_caches()
        except KeyError as exc:
            logger.debug("Python's table of importers changed while it was cleared: %s", exc)


def installed(name: str) -> bool:
    """The library can be imported. Looks again only when it was not found: an add-on may
    have been installed while the app runs."""
    with _lock:
        if _found(name):
            return True
        look_again()
        return _found(name)


def _found(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (KeyError, ValueError):
        return False
