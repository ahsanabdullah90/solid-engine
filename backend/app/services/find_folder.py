"""A watched folder of another computer, found again on this one. Core.

After a database from another computer is loaded, its folders are switched off and their markers
do not belong to this computer, so nothing is scanned (safety rule 8). The person picks the folder;
the files in it are compared with the database by name and SHA-256, without changing anything.
Only after the person's yes to those numbers is a new marker written and the folder re-pointed,
in one transaction after a verified database dump. The person's yes stands in for the old
signature, for this one folder.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_system import AppSetting
from app.services.database_copy import backup_postgres_db
from app.services.hashing import (
    compute_sha256,
    is_database_folder,
    openable_path,
    should_ignore,
)
from app.services.local_runtime import data_root
from app.services.root_marker import check_marker, write_marker
from app.services.workload import WATCHER_PAUSE_KEY

LOADED = "LOADED_ON_NEW_COMPUTER"
FOUND = "ROOT_FOUND_AGAIN"
# Files the app itself set aside are not expected at their place.
_NOT_EXPECTED = (AssetStatus.ARCHIVED, AssetStatus.QUARANTINED, AssetStatus.MISSING)


class FindFolderError(ValueError):
    """A check refused. The message says why in plain words. Nothing was changed."""


@dataclass(frozen=True)
class Match:
    matched: int  # same place in the folder, same content
    changed: int  # same place, other content
    missing: int  # in the database, not in the folder
    new: int  # in the folder, not in the database

    @property
    def enough(self) -> bool:
        """At least half of the files the database holds are there, unchanged."""
        expected = self.matched + self.changed + self.missing
        return self.matched * 2 >= expected


def _inside(full_path: str, root_path: str) -> PurePosixPath:
    """The place in the folder, whichever way the other computer wrote its paths."""
    rest = full_path[len(root_path) :].replace("\\", "/")
    return PurePosixPath(rest.lstrip("/"))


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


async def _refuse_overlap(db: AsyncSession, root: WatchedRoot, folder: Path) -> None:
    others = await db.scalars(select(WatchedRoot.root_path).where(WatchedRoot.id != root.id))
    for other in others:
        there = Path(other)
        if folder == there or folder.is_relative_to(there) or there.is_relative_to(folder):
            raise FindFolderError("This folder overlaps another watched folder.")


async def _expected(db: AsyncSession, root: WatchedRoot) -> list[tuple[PurePosixPath, str | None]]:
    rows = await db.execute(
        select(Asset.full_path, Asset.sha256).where(
            Asset.root_id == root.id, Asset.status.not_in(_NOT_EXPECTED)
        )
    )
    return [(_inside(full_path, root.root_path), sha256) for full_path, sha256 in rows]


def _count_new(folder: Path, known: set[Path], ignore_globs: list[str]) -> int:
    """Files in the folder that the database does not hold, the app's own and ignored ones aside."""
    base = openable_path(folder, always=True)
    new = 0
    for walked, folders, names in os.walk(base):
        here = folder / Path(walked).relative_to(base)
        if "PG_VERSION" in names and is_database_folder(Path(walked)):
            folders[:] = []
            continue
        folders[:] = [f for f in folders if not should_ignore(here / f, folder, ignore_globs)]
        for name in names:
            path = here / name
            if path not in known and not should_ignore(path, folder, ignore_globs):
                new += 1
    return new


def _compare(
    folder: Path,
    expected: list[tuple[PurePosixPath, str | None]],
    ignore_globs: list[str],
) -> Match:
    matched = changed = missing = 0
    for inside, sha256 in expected:
        file = openable_path(folder.joinpath(*inside.parts))
        try:
            if not file.is_file():
                missing += 1
            elif sha256 and str(compute_sha256(file)) == sha256:
                matched += 1
            else:
                changed += 1
        except OSError:
            changed += 1  # there, but it cannot be checked
    known = {folder.joinpath(*inside.parts) for inside, _ in expected}
    return Match(matched, changed, missing, _count_new(folder, known, ignore_globs))


async def look(db: AsyncSession, root_id: uuid.UUID, folder: Path) -> Match:
    """Compare only. Nothing is written, to the database or to the folder."""
    root = await _to_find(db, root_id)
    if not await asyncio.to_thread(folder.is_dir):
        raise FindFolderError("The folder does not exist.")
    await _refuse_overlap(db, root, folder)
    expected = await _expected(db, root)
    return await asyncio.to_thread(_compare, folder, expected, list(root.ignore_globs or []))


async def take_up(
    db: AsyncSession, root_id: uuid.UUID, folder: Path, seen: Match
) -> dict[str, Any]:
    """The person's yes. ``seen`` is what was shown; the folder must still give the same."""
    now = await look(db, root_id, folder)
    if now != seen:
        raise FindFolderError("The folder changed since you looked at it. Look again.")
    if not now.enough:
        raise FindFolderError(
            "Fewer than half of the files are there unchanged: this does not look like the folder."
        )
    root = await _to_find(db, root_id)
    dump = await asyncio.to_thread(backup_postgres_db, str(data_root()), keep_latest=14)
    if dump.get("status") != "ok":
        raise FindFolderError("The safety dump failed, so nothing was changed.")

    old, new = root.root_path, str(folder)
    assets = (await db.scalars(select(Asset).where(Asset.root_id == root.id))).all()
    moved = 0
    for asset in assets:
        if asset.full_path.startswith(old):
            asset.full_path = str(folder.joinpath(*_inside(asset.full_path, old).parts))
            moved += 1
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
