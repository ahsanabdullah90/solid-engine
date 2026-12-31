"""A small file at the top of a folder backup place that says the place is really there.

On Linux and macOS a drive that is not mounted leaves an empty folder on this disk, which looks
like a backup place. Nothing is written into a place whose mark is missing or another one.
The mark holds a random id and nothing about the computer or its files. Reading a backup never
asks for it.
"""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

MARK_FILE = ".solid_backup_place"
_ID = re.compile(r"[0-9a-f]{32}")
PLACE_GONE = "The backup drive is not there. Connect it, or choose the place again."
SAME_DISK_NOTE = (
    "This folder is on the same disk as Solid Engine's data, so it does not protect "
    "against that disk failing."
)


def _id_in(path: Path) -> str:
    """The id in the mark file, or "" when there is no file or it holds anything else.

    A file that is there and cannot be read raises.
    """
    try:
        with open(path, "rb") as f:
            found = f.read(64).decode("ascii", errors="replace").strip()
    except FileNotFoundError:
        return ""
    return found if _ID.fullmatch(found) else ""


def read_mark(place: str | Path) -> str:
    """The id in the place's mark, or "" when there is none that can be read."""
    try:
        return _id_in(Path(place).expanduser() / MARK_FILE)
    except OSError:
        return ""


def ensure_mark(place: str | Path) -> str:
    """The id of the place's mark, written first if there is none. Creates no folder.

    An id that is there already is taken over: two computers may share a place. A mark that
    holds anything else, such as the zeros a power cut can leave, is replaced.
    """
    path = Path(place).expanduser() / MARK_FILE
    if found := _id_in(path):
        return found
    new = secrets.token_hex(16)
    half = path.with_name(f"{MARK_FILE}.{new[:8]}.tmp")
    try:
        with open(half, "x", encoding="ascii") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        if found := _id_in(path):  # the other computer wrote it just now
            return found
        os.replace(half, path)
    finally:
        half.unlink(missing_ok=True)  # our own temporary file, if it is still there
    return new


def same_disk(place: str | Path, data: str | Path) -> bool:
    """Whether both are on one disk. False when either cannot be looked at."""
    try:
        return os.stat(Path(place).expanduser()).st_dev == os.stat(data).st_dev
    except OSError:
        return False
