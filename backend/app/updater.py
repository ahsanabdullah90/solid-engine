"""The steps of an update, written down so that a cut at any point can be recovered from.

Standard library only, and it imports nothing of the app: it runs while the app's code is being
replaced. What the steps do is passed in (``Parts``); ``app.update_run`` does that.

A running program cannot replace itself. The swap is handed to the installer, this process ends
(``EXIT``), and the next start carries on, knowing which version it is.

The rules:

- The journal is written, and on the disk, before what it describes happens.
- "accepted" is the commit point. Before it, any failure or cut goes back to the old version,
  and to the database copy if the new version had started on the database. After it, the copy is
  never put back: the app may have worked since. So the app is started only once "accepted" (or
  "gone back") is known to be on the disk.
- ``recover`` must run at every start, before any part of the app is started.

The journal outlives the code that wrote it (the old and the new version both read it), so fields
are only ever added, each with a default.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path

# What the caller does next.
START = "start"  # start the app as usual
EXIT = "exit"  # a swap was handed over: end this process now, starting nothing

UPDATING = "updating"
GOING_BACK = "going_back"
ACCEPTED = "accepted"
GONE_BACK = "gone_back"
_UNFINISHED = (UPDATING, GOING_BACK)
_INSTALLING = "installing"
_SWAP_BACK_TRIES = 2


class UpdaterError(RuntimeError):
    """The update is not finished, so the app must not be started."""


@dataclass(frozen=True)
class Parts:
    """What the updater can do. Every one must be safe to run again after a cut.

    ``apply_package`` and ``put_back_package`` hand a swap over to happen once this process has
    ended. They either hand it over and return, or raise having handed over nothing.
    """

    stop: Callable[[], None]  # every part of the app, the database included
    database_only: Callable[[], None]
    take_copy: Callable[[], str]  # returns the path of a proven copy
    apply_package: Callable[[str], None]  # hands over: that version's program
    migrate: Callable[[], None]
    check_start: Callable[[], None]  # starts in check mode; raises when unhealthy
    put_back_package: Callable[[str], None]  # hands over: the version to go back to
    restore_copy: Callable[[str], None]


@dataclass
class Journal:
    old: str
    new: str
    state: str = UPDATING
    step: str = ""
    copy: str = ""
    package_touched: bool = False
    database_touched: bool = False
    database_restored: bool = False
    swaps_back: int = 0
    failure: str = ""
    old_check_failure: str = ""
    settled: bool = False  # the final state is known to be on the disk
    told: bool = False  # the person has been told that it went back


def read_journal(path: Path) -> Journal | None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        record = json.loads(text)
        known = {f.name for f in fields(Journal)}
        journal = Journal(**{k: v for k, v in record.items() if k in known})
    except (ValueError, TypeError, AttributeError) as exc:
        raise UpdaterError(f"The update journal cannot be read: {path.name}") from exc
    if journal.state not in (*_UNFINISHED, ACCEPTED, GONE_BACK):
        raise UpdaterError(f"The update journal is in an unknown state: {journal.state}")
    return journal


def _save(path: Path, journal: Journal) -> None:
    """Written aside and moved into place, so a cut leaves the old journal or the new one.

    Returns only once the move itself is on the disk.
    """
    part = path.with_name(path.name + ".tmp")
    with part.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(journal)))
        handle.flush()
        os.fsync(handle.fileno())
    _move_into_place(part, path)


def _move_into_place(part: Path, path: Path) -> None:
    if sys.platform == "win32":
        # MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH: back only when it is on the disk.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel32.MoveFileExW(str(part), str(path), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    os.replace(part, path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def mark_told(path: Path) -> None:
    """The person has been told what became of the update."""
    journal = read_journal(path)
    if journal is not None and not journal.told:
        journal.told = True
        _save(path, journal)


def update(path: Path, old: str, new: str, parts: Parts) -> str:
    """Begin going from ``old`` to ``new``. Returns what the caller does next."""
    before = read_journal(path)
    if before is not None and before.state in _UNFINISHED:
        raise UpdaterError("An unfinished update has to be recovered first.")
    journal = Journal(old=old, new=new)

    def forward() -> str:
        _step(path, journal, "stopping")
        parts.stop()
        _step(path, journal, "starting the database")
        parts.database_only()
        _step(path, journal, "copying the database")
        journal.copy = parts.take_copy()
        journal.package_touched = True
        _step(path, journal, _INSTALLING)
        parts.stop()  # the program folder holds the database programs too
        parts.apply_package(journal.new)
        return EXIT

    return _or_go_back(path, journal, old, parts, forward)


def recover(path: Path, running: str, parts: Parts) -> str:
    """Carry on, at the start of version ``running``. Returns what the caller does next."""
    journal = read_journal(path)
    if journal is None:
        return START
    if journal.state not in _UNFINISHED:
        if not journal.settled:
            # It may have been seen in memory only: nothing may start before it is on the disk.
            _record(path, journal)
            _settle(path, journal)
        return START
    if journal.state == UPDATING and journal.step == _INSTALLING and running == journal.new:

        def forward() -> str:
            journal.database_touched = True
            _step(path, journal, "updating the database")
            parts.database_only()
            parts.migrate()
            _step(path, journal, "checking")
            parts.check_start()
            parts.stop()
            journal.state = ACCEPTED
            _save(path, journal)
            _settle(path, journal)
            return START

        return _or_go_back(path, journal, running, parts, forward)
    journal.failure = journal.failure or f"{journal.step}: the update did not get through"
    return _go_back(path, journal, running, parts)


def _said(exc: BaseException) -> str:
    """What went wrong, for the log and the screen: an OSError's own text holds full paths."""
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    return str(exc)


def _step(path: Path, journal: Journal, name: str) -> None:
    journal.step = name
    _save(path, journal)


def _record(path: Path, journal: Journal) -> None:
    try:
        _save(path, journal)
    except OSError as exc:
        raise UpdaterError(
            f"The update journal cannot be written ({_said(exc)}). Start again."
        ) from exc


def _settle(path: Path, journal: Journal) -> None:
    """Only ever after a save that returned: whoever sees the mark need not write again.

    So a full disk months later does not keep the app from starting.
    """
    journal.settled = True
    with contextlib.suppress(OSError):
        _save(path, journal)


def _or_go_back(
    path: Path, journal: Journal, running: str, parts: Parts, forward: Callable[[], str]
) -> str:
    try:
        return forward()
    except Exception as exc:
        # What was written is the truth: the failure may have come while saving.
        saved = read_journal(path)
        if saved is None or (saved.old, saved.new) != (journal.old, journal.new):
            raise  # nothing was recorded, so nothing was done
        if saved.state == ACCEPTED:
            raise UpdaterError(
                f"The update is in, but it is not safely recorded ({_said(exc)}). Start again."
            ) from exc
        saved.failure = f"{saved.step}: {_said(exc)}"
        return _go_back(path, saved, running, parts)


def _go_back(path: Path, journal: Journal, running: str, parts: Parts) -> str:
    try:
        journal.state = GOING_BACK
        _save(path, journal)
        parts.stop()
        if journal.package_touched and running != journal.old:
            if journal.swaps_back >= _SWAP_BACK_TRIES:
                raise UpdaterError(
                    f"Version {journal.old} could not be put back. Install {journal.old} again; "
                    "the app then finishes going back."
                )
            journal.swaps_back += 1
            _step(path, journal, "putting the old version back")
            parts.put_back_package(journal.old)
            return EXIT
        if journal.database_touched and not journal.database_restored:
            parts.database_only()
            parts.restore_copy(journal.copy)
            journal.database_restored = True
            _save(path, journal)
        if journal.package_touched:
            # Nothing is left to go back to, so a failed check is reported, not looped on.
            try:
                parts.check_start()
            except Exception as exc:
                journal.old_check_failure = _said(exc)
            parts.stop()
        journal.state = GONE_BACK
        _save(path, journal)
        _settle(path, journal)
        return START
    except UpdaterError:
        raise
    except Exception as exc:
        raise UpdaterError(
            f"Going back to {journal.old} is not finished ({_said(exc)}). Start again to retry."
        ) from exc
