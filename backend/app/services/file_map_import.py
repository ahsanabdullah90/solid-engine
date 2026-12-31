"""Read another computer's map of files.

The file is untrusted: limits are checked while it is unpacked, every line has a fixed shape,
and anything else refuses the whole file. It is read behind the request, in one transaction,
so the map that was there stays until the new one is complete. A path from it is only ever
shown: never opened, joined to a path of this computer, or acted on.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import shutil
import tempfile
import zlib
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import utcnow
from app.db.models_map import FileMap, FileMapEntry
from app.db.session import AsyncSessionLocal
from app.paths import THUMBNAILS_DIR
from app.services import file_map, settings_file
from app.services.settings_import import _CONTROL

logger = logging.getLogger("solid_engine.file_map")

BAD = "This is not a map this version can read. Nothing was changed."
TOO_BIG = "The map is over the limit of 500,000 files or 300 MB. Nothing was changed."
BATCH = 2000
# The uploaded map holds private names, so its copy stays in the app's own folder.
COPY_DIR = THUMBNAILS_DIR.parent / "reading_maps"


class NotAMap(ValueError):
    """The message is shown to the person as is."""


class _Line(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*")
    @classmethod
    def _plain_text(cls, value: object) -> object:
        if isinstance(value, str) and _CONTROL.search(value):
            raise ValueError("Not plain text.")
        if isinstance(value, datetime) and (
            value.tzinfo is None or not file_map.DATE_MIN <= value <= file_map.DATE_MAX
        ):
            raise ValueError("Not a date of a map.")
        return value


class _Head(_Line):
    solid_engine_map: int = Field(ge=file_map.FORMAT, le=file_map.FORMAT)
    pc: str = Field(min_length=1, max_length=64)
    written: datetime


class _Folder(_Line):
    name: str = Field(min_length=1, max_length=200)
    private: bool
    drive: str = Field(default="", max_length=255)
    drive_kind: str | None = Field(default=None, max_length=20)
    drive_seen: datetime | None = None
    checked: datetime | None = None


class _File(_Line):
    f: str = Field(min_length=1, max_length=file_map.MAX_PATH)
    size: int = Field(ge=0, le=2**62)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    modified: datetime | None = None
    missing_since: datetime | None = None
    seen: datetime | None = None
    private: bool


class _Lines:
    """The unpacked lines, counted as they come out."""

    def __init__(self, file: IO[bytes]) -> None:
        self.packed = gzip.GzipFile(fileobj=file, mode="rb")
        self.size = 0

    def next(self) -> dict[str, Any] | None:
        try:
            line = self.packed.readline(file_map.MAX_LINE + 1)
            if not line:
                return None
            self.size += len(line)
            if self.size > file_map.MAX_UNPACKED:
                raise NotAMap(TOO_BIG)
            if len(line) > file_map.MAX_LINE:
                raise NotAMap(BAD)
            value = json.loads(line)
        except (OSError, EOFError, zlib.error, ValueError, RecursionError) as exc:
            if isinstance(exc, NotAMap):
                raise
            raise NotAMap(BAD) from exc
        if not isinstance(value, dict):
            raise NotAMap(BAD)
        return value


def _head(lines: _Lines) -> _Head:
    try:
        return _Head.model_validate(lines.next())
    except ValidationError as exc:
        raise NotAMap(BAD) from exc


def read_head(file: IO[bytes]) -> tuple[str, datetime]:
    """The computer's name and when the map was written, from its first line only."""
    file.seek(0)
    head = _head(_Lines(file))
    return head.pc, head.written


def _batch(lines: _Lines, folder: list[_Folder], count: int) -> list[dict[str, Any]]:
    """The next rows to insert. `folder` holds the folder the file lines belong to."""
    rows: list[dict[str, Any]] = []
    while len(rows) < BATCH:
        value = lines.next()
        if value is None:
            break
        try:
            if value.keys() == {"folder"}:
                folder[:] = [_Folder.model_validate(value["folder"])]
                continue
            item = _File.model_validate(value)
        except ValidationError as exc:
            raise NotAMap(BAD) from exc
        parts = PurePosixPath(item.f).parts
        if not folder or item.f.startswith("/") or ".." in parts or not parts:
            raise NotAMap(BAD)
        if count + len(rows) >= file_map.MAX_ENTRIES:
            raise NotAMap(TOO_BIG)
        rows.append(
            {
                "folder": folder[0].name,
                "drive": folder[0].drive,
                "drive_seen_at": folder[0].drive_seen,
                "path": item.f,
                "name": parts[-1],
                "size_bytes": item.size,
                "sha256": item.sha256,
                "modified_at": item.modified,
                "missing_since": item.missing_since,
                "seen_at": item.seen,
                "private": item.private,
            }
        )
    return rows


async def load(db: AsyncSession, file: IO[bytes]) -> int:
    """Put the map in place of the one of the same computer. Does not commit."""
    file.seek(0)
    lines = _Lines(file)
    head = await asyncio.to_thread(_head, lines)
    await db.execute(delete(FileMap).where(FileMap.pc == head.pc))  # seen only on commit
    kept = FileMap(pc=head.pc, written_at=head.written, imported_at=utcnow())
    db.add(kept)
    await db.flush()
    folder: list[_Folder] = []
    count = 0
    while rows := await asyncio.to_thread(_batch, lines, folder, count):
        await db.execute(insert(FileMapEntry), [{**row, "map_id": kept.id} for row in rows])
        count += len(rows)
    kept.entries = count
    await db.flush()
    return count


# What is being read, or how the last reading ended. One at a time; forgotten on restart,
# which also undoes a reading that had not finished.
_state: dict[str, Any] = {}
_tasks: set[asyncio.Task[None]] = set()


def state() -> dict[str, Any] | None:
    return dict(_state) if _state else None


def busy() -> bool:
    return _state.get("state") == "reading"


async def _run(path: Path) -> None:
    try:
        with path.open("rb") as file:
            async with AsyncSessionLocal() as db:
                count = await load(db, file)
                await db.commit()
        _state.update(state="done", message=f"Read: {count} files.")
    except NotAMap as exc:
        _state.update(state="failed", message=str(exc))
    except Exception:
        logger.exception("A map could not be read")
        _state.update(state="failed", message="The map could not be read. Nothing was changed.")
    finally:
        path.unlink(missing_ok=True)  # our own copy of the upload


def clear_map_copies() -> None:
    """Remove the app's own map copies, also what a power cut left behind."""
    shutil.rmtree(COPY_DIR, ignore_errors=True)


def _keep_copy(file: IO[bytes]) -> Path:
    file.seek(0)
    COPY_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="solid-map-", dir=COPY_DIR, delete=False) as copy:
        shutil.copyfileobj(file, copy)
        return Path(copy.name)


async def start(file: IO[bytes], pc: str) -> None:
    if busy():  # another upload got here while this one was being checked
        raise NotAMap("A map is being read. Wait until it is done.")
    _state.clear()
    _state.update(state="reading", pc=pc, message="Reading.")
    try:
        path = await asyncio.to_thread(_keep_copy, file)
    except OSError as exc:
        _state.clear()
        raise NotAMap("The map could not be copied for reading. Nothing was changed.") from exc
    task = asyncio.create_task(_run(path))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def question(db: AsyncSession, pc: str, written: datetime, replace: bool, own: bool):
    """What the person has to say yes to before this map is read, or None."""
    if pc == settings_file.pc_name() and not own:
        return "own_pc", (
            f"This map was written by a computer called {pc}, the name of this one. "
            "It is probably an older map of this computer. Read it anyway?"
        )
    there = await db.scalar(select(FileMap).where(FileMap.pc == pc))
    if there is not None and not replace:
        return "replace", (
            f"A map of {pc} written on {there.written_at.date()} is here. Replace it with the "
            f"one written on {written.date()}?"
        )
    return None
