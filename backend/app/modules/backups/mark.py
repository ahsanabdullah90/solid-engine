"""A small file at the top of a folder backup place that says the place is really there.

On Linux and macOS a drive that is not mounted leaves an empty folder on this disk, which looks
like a backup place. Nothing is written into a place whose mark is missing or another one.
The mark holds a random id and nothing about the computer or its files. Reading a backup never
asks for it.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

MARK_FILE = ".solid_backup_place"
PLACE_GONE = "The backup drive is not there. Connect it, or choose the place again."
SAME_DISK_NOTE = (
    "This folder is on the same disk as Solid Engine's data, so it does not protect "
    "against that disk failing."
)


def read_mark(place: str | Path) -> str:
    """The id in the place's mark, or "" when there is none that can be read."""
    try:
        with open(Path(place).expanduser() / MARK_FILE, encoding="ascii", errors="replace") as f:
            return f.read(64).strip()
    except OSError:
        return ""


def ensure_mark(place: str | Path) -> str:
    """The id of the place's mark, written first if there is none. Creates no folder.

    An id that is there already is taken over: two computers may share a place.
    """
    path = Path(place).expanduser() / MARK_FILE
    if found := read_mark(place):
        return found
    new = secrets.token_hex(16)
    try:
        with open(path, "x", encoding="ascii") as f:
            f.write(new)
    except FileExistsError:
        if found := read_mark(place):  # the other computer wrote it just now
            return found
        if path.stat().st_size:
            raise  # it is there and cannot be read: left as it is
        path.write_text(new, encoding="ascii")  # empty: a write that was cut off
    return new


def same_disk(place: str | Path, data: str | Path) -> bool:
    """Whether both are on one disk. False when either cannot be looked at."""
    try:
        return os.stat(Path(place).expanduser()).st_dev == os.stat(data).st_dev
    except OSError:
        return False
