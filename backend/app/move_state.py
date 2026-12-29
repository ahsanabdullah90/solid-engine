"""The two small files that say how far a move of the app's data to its own folder has got.

The **marker** sits in the copy of the app being moved from (the clone) and stops that copy from
running. The **journal** sits in the new data folder. Both are only ever replaced whole, so a
power cut leaves the old one or the new one. A file that is there and cannot be read stops
everything: what it said is never guessed.

Standard library only, so that launchers and supervisors can read it before anything is loaded.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app import paths

MARKER_NAME = ".solid_moving.json"
LOCK_NAME = ".solid_moving.lock"
JOURNAL_NAME = "move.json"

# What a marker says.
MOVING = "moving"
MOVED = "moved"

# What a journal says, in the order they happen.
MARKING = "marking"
DUMPING = "dumping"
COPYING = "copying"
VERIFYING = "verifying"
TRYING = "trying"
SWITCHED = "switched"
DONE = "done"
CANCELLING = "cancelling"
CANCELLED = "cancelled"
JOURNAL_STATES = (
    MARKING,
    DUMPING,
    COPYING,
    VERIFYING,
    TRYING,
    SWITCHED,
    DONE,
    CANCELLING,
    CANCELLED,
)

# The database was copied with everything else, or it lives in a folder of its own (DATA_DIR).
COPIED = "copied"
OWN_FOLDER = "data_dir"


class Unreadable(RuntimeError):
    """A marker or journal is there but does not say anything that can be acted on."""


class MoveBusy(RuntimeError):
    """The move is being worked on by a program that is still running."""


class CannotCancel(RuntimeError):
    """The move is too far along to be taken back."""


@dataclass(frozen=True)
class Marker:
    state: str
    destination: str
    can_cancel: bool = True


@dataclass(frozen=True)
class Journal:
    state: str
    clone: str
    database: str = COPIED
    can_cancel: bool = True


def write_whole(path: Path, content: dict[str, Any]) -> None:
    """Replace a file in one step, and have it on the disk before going on."""
    part = path.with_name(path.name + ".tmp")
    with part.open("w", encoding="utf-8") as out:
        json.dump(content, out, indent=1)
        out.flush()
        os.fsync(out.fileno())
    os.replace(part, path)
    sync_folder(path.parent)


def sync_folder(folder: Path) -> None:
    """Have a change of names in a folder on the disk. Windows has no way to ask for it."""
    if sys.platform == "win32":
        return
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise Unreadable(f"{path} cannot be read ({type(exc).__name__}).") from exc
    try:
        content = json.loads(text)
    except ValueError as exc:
        raise Unreadable(f"{path} cannot be read: it is damaged.") from exc
    if not isinstance(content, dict):
        raise Unreadable(f"{path} cannot be read: it is damaged.")
    return content


def read_marker(program: Path) -> Marker | None:
    path = program / MARKER_NAME
    content = _read(path)
    if content is None:
        return None
    state, destination = content.get("state"), content.get("destination")
    can_cancel = content.get("can_cancel")
    if state not in (MOVING, MOVED) or not isinstance(destination, str) or not destination:
        raise Unreadable(f"{path} cannot be read: it is damaged.")
    if not isinstance(can_cancel, bool):
        raise Unreadable(f"{path} cannot be read: it is damaged.")
    return Marker(state, destination, can_cancel)


def write_marker(program: Path, marker: Marker) -> None:
    write_whole(program / MARKER_NAME, asdict(marker))


def remove_marker(program: Path) -> None:
    """Take the app's own marker away: the clone may run again."""
    (program / MARKER_NAME).unlink(missing_ok=True)
    if program.is_dir():
        sync_folder(program)


def read_journal(data_home: Path) -> Journal | None:
    path = data_home / JOURNAL_NAME
    content = _read(path)
    if content is None:
        return None
    state, clone = content.get("state"), content.get("clone")
    database, can_cancel = content.get("database"), content.get("can_cancel")
    if state not in JOURNAL_STATES or not isinstance(clone, str) or not clone:
        raise Unreadable(f"{path} cannot be read: it is damaged.")
    if database not in (COPIED, OWN_FOLDER) or not isinstance(can_cancel, bool):
        raise Unreadable(f"{path} cannot be read: it is damaged.")
    return Journal(state, clone, database, can_cancel)


def write_journal(data_home: Path, journal: Journal) -> None:
    write_whole(data_home / JOURNAL_NAME, asdict(journal))


def clone_refusal(program: Path | None = None) -> str | None:
    """Why the parts of the app in this program folder may not run, or None."""
    program = program or paths.PROGRAM_DIR
    try:
        marker = read_marker(program)
    except Unreadable as exc:
        return f"{exc} Solid Engine does not start until this is settled."
    if marker is None:
        return None
    if marker.state == MOVED:
        return f"This copy of Solid Engine has moved to {marker.destination}. Start it from there."
    way_back = (
        f" To cancel the move, run in the backend folder: {_cancel_command()}"
        if marker.can_cancel
        else ""
    )
    return (
        f"This copy of Solid Engine is being moved to {marker.destination}. Finish the move there."
        + way_back
    )


def unfinished_move(data_home: Path | None = None) -> str | None:
    """Why the worker and the watcher may not run on this data yet, or None.

    Until the person has accepted the first start after a move, nothing works on its own: the
    copy left behind is still the one that can be gone back to.
    """
    try:
        journal = read_journal(data_home or paths.DATA_HOME)
    except Unreadable as exc:
        return f"{exc} Solid Engine does not start until this is settled."
    if journal is None or journal.state == DONE:
        return None
    return "The move to the new data folder is not finished. Open Solid Engine and finish it."


def clone_left_behind(data_home: Path | None = None) -> Path | None:
    """The program folder a move was made from, as the new data folder remembers it."""
    try:
        journal = read_journal(data_home or paths.DATA_HOME)
    except Unreadable:
        return None  # the start of the app is refused for this, see unfinished_move
    if journal is None or journal.state == CANCELLED:
        return None
    return Path(journal.clone).resolve()


def belongs_to_moved_copy(folder: Path) -> bool:
    """True when a folder is, holds or sits in a copy of the app that a move is leaving behind.

    Its database and secrets stay there, so it is still one of the app's own places.
    """
    folder = folder.resolve()
    if any(os.path.lexists(place / MARKER_NAME) for place in (folder, *folder.parents)):
        return True
    clone = clone_left_behind()
    return clone is not None and (clone.is_relative_to(folder) or folder.is_relative_to(clone))


def _cancel_command() -> str:
    python = r".venv\Scripts\python.exe" if sys.platform == "win32" else ".venv/bin/python"
    return f"{python} scripts/local_services.py cancel-move"


@contextlib.contextmanager
def held_lock(program: Path) -> Iterator[None]:
    """One program at a time works on a clone's move. The system frees it if that program dies."""
    with (program / LOCK_NAME).open("a+b") as handle:
        try:
            _lock(handle.fileno())
        except OSError as exc:
            raise MoveBusy(
                "The move is being worked on. Close Solid Engine there first, then try again."
            ) from exc
        try:
            yield
        finally:
            _unlock(handle.fileno())


if sys.platform == "win32":
    import msvcrt

    def _lock(handle: int) -> None:
        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)

    def _unlock(handle: int) -> None:
        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


def cancel_from_clone(program: Path | None = None) -> str:
    """Take the move back from the copy being moved. The new data folder is left as it is."""
    program = program or paths.PROGRAM_DIR
    with held_lock(program):
        marker = read_marker(program)
        if marker is None:
            return "No move is under way. Solid Engine can be started as usual."
        if marker.state == MOVED or not marker.can_cancel:
            raise CannotCancel(
                f"The move to {marker.destination} can no longer be taken back: what is there is "
                "now newer than what is here."
            )
        remove_marker(program)
    return (
        "The move is cancelled. Solid Engine here can be started as usual. What was already "
        f"copied to {marker.destination} holds your database and secrets; you may delete it."
    )
