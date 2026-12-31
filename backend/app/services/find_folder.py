"""A watched folder of another computer, found again on this one. Core.

After a database from another computer is loaded, its folders are switched off and their markers
do not belong to this computer, so nothing is scanned (safety rule 8). The person picks the folder;
the files in it are compared with the database by place and size, and a fixed sample by SHA-256,
without changing anything or downloading a file that is only online.
Only after the person's yes to those numbers is a new marker written and the folder re-pointed,
in one transaction after a verified database dump. The person's yes stands in for the old
signature, for this one folder.
"""

from __future__ import annotations

import asyncio
import os
import stat
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AssetStatus, AuditLog, WatchedRoot
from app.db.models_system import AppSetting
from app.services.database_copy import backup_postgres_db
from app.services.folder_records import (
    Records,
    below,
    inside,
    keep_copies,
    move_records,
    records_under,
)
from app.services.hashing import (
    compute_sha256,
    is_database_folder,
    is_online_only,
    openable_path,
    should_ignore,
)
from app.services.local_runtime import data_root
from app.services.root_marker import check_marker, write_marker
from app.services.workload import WATCHER_PAUSE_KEY

LOADED = "LOADED_ON_NEW_COMPUTER"
FOUND = "ROOT_FOUND_AGAIN"
SAMPLE_FILES = 200  # compared by content; the first scan checks the rest
SAMPLE_BYTES = 2 * 1024**3
# Files the app itself set aside are not expected at their place.
_NOT_EXPECTED = (AssetStatus.ARCHIVED, AssetStatus.QUARANTINED, AssetStatus.MISSING)


class FindFolderError(ValueError):
    """A check refused. The message says why in plain words. Nothing was changed."""


@dataclass(frozen=True)
class Match:
    matched: int  # same place in the folder, same size, and same content where it was compared
    changed: int  # same place, other size or content
    missing: int  # in the database, not in the folder
    new: int  # in the folder, not in the database
    checked: int  # of matched and changed: compared by content, the others by size
    checked_same: int
    online: int  # only online: not opened, so not downloaded and not checked
    other_marker: bool  # another computer, or another watched folder, marked this folder

    @property
    def expected(self) -> int:
        return self.matched + self.changed + self.missing

    @property
    def enough(self) -> bool:
        """At least half of the files the database holds are there and unchanged, and at least
        half of those compared by content are the same."""
        return (
            self.expected > 0
            and self.matched * 2 >= self.expected
            and self.checked_same * 2 >= self.checked
        )


async def folders_to_find(db: AsyncSession) -> list[WatchedRoot]:
    """Folders that came with a loaded database and have not been found here yet."""
    loaded = await db.scalar(
        select(func.max(AuditLog.created_at)).where(AuditLog.action_type == LOADED)
    )
    if loaded is None:
        return []
    found = {
        row.get("root_id")
        for row in await db.scalars(
            select(AuditLog.details).where(
                AuditLog.action_type == FOUND, AuditLog.created_at > loaded
            )
        )
    }
    roots = await db.scalars(
        select(WatchedRoot).where(WatchedRoot.created_at < loaded).order_by(WatchedRoot.created_at)
    )
    out = []
    for root in roots:
        if str(root.id) in found:
            continue
        here = Path(root.root_path)
        if await asyncio.to_thread(here.is_dir):
            if await asyncio.to_thread(check_marker, here, str(root.id)) == "ok":
                continue
        out.append(root)
    return out


async def _to_find(db: AsyncSession, root_id: uuid.UUID) -> WatchedRoot:
    for root in await folders_to_find(db):
        if root.id == root_id:
            return root
    raise FindFolderError("This folder does not need to be found again.")


async def _old_paths(db: AsyncSession) -> dict[str, str]:
    """Where each folder already taken up was on the other computer."""
    rows = await db.execute(
        select(AuditLog.details, AuditLog.source_path).where(AuditLog.action_type == FOUND)
    )
    return {str(details.get("root_id")): old for details, old in rows if details and old}


async def _refuse_overlap(db: AsyncSession, root: WatchedRoot, folder: Path) -> None:
    """No overlap with another watched folder, except the one the two had before: a folder that
    held another watched folder still does."""
    was = await _old_paths(db)
    others = await db.execute(
        select(WatchedRoot.id, WatchedRoot.root_path).where(WatchedRoot.id != root.id)
    )
    for other_id, other in others:
        there = Path(other)
        if not (folder == there or folder.is_relative_to(there) or there.is_relative_to(folder)):
            continue
        before = was.get(str(other_id))
        if before and below(before, root.root_path):
            if there == folder.joinpath(*inside(before, root.root_path).parts):
                continue
        if before and below(root.root_path, before):
            if folder == there.joinpath(*inside(root.root_path, before).parts):
                continue
        raise FindFolderError("This folder overlaps another watched folder.")


def _count_new(folder: Path, known: set[str], skip: set[str], ignore_globs: list[str]) -> int:
    """Files in the folder that the database does not hold, the app's own and ignored ones aside."""
    base = openable_path(folder, always=True)
    new = 0
    for walked, folders, names in os.walk(base):
        here = folder / Path(walked).relative_to(base)
        if "PG_VERSION" in names and is_database_folder(Path(walked)):
            folders[:] = []
            continue
        folders[:] = [
            f
            for f in folders
            if os.path.normcase(here / f) not in skip
            and not should_ignore(here / f, folder, ignore_globs)
        ]
        for name in names:
            path = here / name
            if os.path.normcase(path) not in known and not should_ignore(
                path, folder, ignore_globs
            ):
                new += 1
    return new


def _sample(present: list[tuple[Path, int, str]]) -> list[tuple[Path, int, str]]:
    """A fixed pick spread over the folder, so that a large one does not take hours."""
    ordered = sorted(present, key=lambda item: os.path.normcase(item[0]))
    step = max(1, len(ordered) // SAMPLE_FILES)
    picked, total = [], 0
    for item in ordered[::step][:SAMPLE_FILES]:
        if total + item[1] <= SAMPLE_BYTES:
            picked.append(item)
            total += item[1]
    return picked


def _compare(folder: Path, root_id: str, known: Records, old: str, globs: list[str]) -> Match:
    changed = missing = online = same_size = 0
    present: list[tuple[Path, int, str]] = []
    paths: set[str] = set()
    for _id, full_path, size, sha256, status in known.assets:
        place = folder.joinpath(*inside(full_path, old).parts)
        paths.add(os.path.normcase(place))
        if status in _NOT_EXPECTED:
            continue
        try:
            st = openable_path(place).stat()
        except FileNotFoundError:
            missing += 1
            continue
        except OSError:
            changed += 1  # there, but it cannot be checked
            continue
        if not stat.S_ISREG(st.st_mode):
            missing += 1
        elif is_online_only(st):
            online += 1
        elif size is not None and st.st_size != size:
            changed += 1
        else:
            same_size += 1
            if sha256:
                present.append((place, st.st_size, sha256))
    checked = checked_same = 0
    for place, _size, sha256 in _sample(present):
        checked += 1
        try:
            checked_same += str(compute_sha256(openable_path(place))) == sha256
        except OSError:
            pass  # there, but it cannot be read
    differ = checked - checked_same
    skip = {os.path.normcase(folder.joinpath(*inside(n, old).parts)) for n in known.nested}
    return Match(
        matched=same_size - differ,
        changed=changed + differ,
        missing=missing,
        new=_count_new(folder, paths, skip, globs),
        checked=checked,
        checked_same=checked_same,
        online=online,
        other_marker=check_marker(folder, root_id) == "not_ours",
    )


async def look(db: AsyncSession, root_id: uuid.UUID, folder: Path) -> Match:
    """Compare only. Nothing is written, to the database or to the folder."""
    root = await _to_find(db, root_id)
    if not await asyncio.to_thread(folder.is_dir):
        raise FindFolderError("The folder does not exist.")
    await _refuse_overlap(db, root, folder)
    known = await records_under(db, root)
    return await asyncio.to_thread(
        _compare, folder, str(root.id), known, root.root_path, list(root.ignore_globs or [])
    )


async def take_up(
    db: AsyncSession, root_id: uuid.UUID, folder: Path, seen: Match
) -> dict[str, Any]:
    """The person's yes. ``seen`` is what was shown; the folder must still give the same."""
    now = await look(db, root_id, folder)
    if now != seen:
        raise FindFolderError("The folder changed since you looked at it. Look again.")
    if now.expected == 0:
        raise FindFolderError(
            "There is no file here to compare by. Add it as a new folder instead."
            if not now.online
            else "All files here are only online. Make them available on this computer first."
        )
    if not now.enough:
        raise FindFolderError(
            "Fewer than half of the files are there unchanged: this does not look like the folder."
        )
    root = await _to_find(db, root_id)
    keep = await keep_copies(db)
    dump = await asyncio.to_thread(backup_postgres_db, str(data_root()), keep_latest=keep)
    if dump.get("status") != "ok":
        raise FindFolderError("The safety dump failed, so nothing was changed.")

    old, new = root.root_path, str(folder)
    moved, nested = await move_records(db, root, new)
    root.root_path = new
    root.drive_label = root.drive_serial = None  # the next scan reads this disk
    paused = await db.get(AppSetting, WATCHER_PAUSE_KEY)
    if paused is None:
        root.enabled = True
    else:  # "Pause everything" is on: it starts when the person resumes
        paused.value = sorted({*(paused.value or []), str(root.id)})
    db.add(
        AuditLog(
            action_type=FOUND,
            source_path=old,
            dest_path=new,
            details={
                "root_id": str(root.id),
                "files_updated": moved,
                "nested": nested,
                **asdict(now),
                "at": datetime.now(UTC).isoformat(),
            },
            reversible=False,
        )
    )
    await db.flush()  # every change is accepted by the database before the folder is touched
    try:
        await asyncio.to_thread(write_marker, folder, str(root.id))
    except OSError as exc:
        await db.rollback()
        raise FindFolderError(
            "The folder could not be written to, so nothing was changed."
        ) from exc
    await db.commit()
    return {"root_id": str(root.id), "new_path": new, "files_updated": moved}
