"""Where each watched folder's copies are, and how old, read from what the runs recorded.

Nothing is guessed, and the answer must never look better than the truth: a folder a run did not
record has no copy from that run, and a copy counts towards 3-2-1 only when it is complete, not
older than a month, at a place without known damage, and not on the folder's own drive.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, WatchedRoot
from app.modules.backups.runner import (
    INCOMPLETE,
    is_cloud_target,
    repository_is_offsite,
    split_subfolder_levels,
)
from app.modules.backups.verified import BACKUP_ACTIONS, damaged_places, loaded_here_at
from app.services.workload import WorkLevel, as_level, is_system_path

CLOUD = "cloud"
SAME_DRIVE = "same_drive"
OTHER_DRIVE = "other_drive"
UNKNOWN = "unknown"  # the place cannot be looked at now, such as an unplugged drive
COPIED = ("ok", "partial", INCOMPLETE)
FRESH = timedelta(days=31)


@dataclass
class _Copy:
    place: str
    dest: str | None  # a plain copy's own folder; None for a restic repository
    complete: bool
    made_at: datetime


def _folder_copy(row: AuditLog, folder: Path, mark: str) -> _Copy | None:
    """The copy this run made of `folder` (resolved), whose plain copies end in `mark`."""
    details = row.details or {}
    restic = details if row.action_type == "RESTIC_SNAPSHOT" else details.get("restic") or {}
    if restic:
        repository = restic.get("repository")
        if not repository or restic.get("status") not in COPIED:
            return None
        if not any(folder.is_relative_to(p) for p in restic.get("paths") or []):
            return None
        return _Copy(str(repository), None, restic.get("status") == "ok", row.created_at)
    for entry in (details.get("projects") or {}).values():
        dest = str(entry.get("dest") or "")
        if not dest.replace("\\", "/").rstrip("/").endswith(mark):
            continue
        if entry.get("status") not in COPIED:
            return None
        if (entry.get("verification") or {}).get("ok") is False:
            return None
        return _Copy(str(row.dest_path), dest, entry.get("status") == "ok", row.created_at)
    return None


def _look(copy: _Copy, folder: Path) -> tuple[str, bool]:
    """(kind of place, whether the recorded copy is no longer there)."""
    restic = copy.dest is None
    if repository_is_offsite(copy.place) if restic else is_cloud_target(copy.place):
        return CLOUD, False
    # For a repository the place to reach is the folder that holds it.
    reach = Path(copy.place).parent if restic else Path(copy.place)
    try:
        same = os.stat(reach).st_dev == os.stat(folder).st_dev
    except OSError:
        return UNKNOWN, False
    there = Path(copy.place, "config").is_file() if restic else Path(str(copy.dest)).is_dir()
    return SAME_DRIVE if same else OTHER_DRIVE, not there


def verdict(copies: list[dict[str, Any]]) -> str:
    """Against 3-2-1: the files and two copies, two kinds of place, one away from the computer."""
    if not copies:
        return "none"
    sound = [c for c in copies if c["complete"] and not (c["damaged"] or c["gone"])]
    fresh = [c for c in sound if not c["old"] and c["kind"] != UNKNOWN]
    if not fresh:
        return "old" if any(c["old"] for c in sound) else "nothing_counts"
    apart = [c for c in fresh if c["kind"] != SAME_DRIVE]  # the same drive fails with the files
    if not apart:
        return "same_drive_only"
    if all(c["kind"] != CLOUD for c in apart):
        return "nothing_away"
    return "met" if len(apart) >= 2 else "one_copy"


def _not_backed_up(root: WatchedRoot) -> str | None:
    """Why this folder is left out of backups; None if it is backed up."""
    if not root.enabled:
        return "watching it is switched off"
    if as_level(root.processing_level) not in (WorkLevel.READ, WorkLevel.FULL):
        return "its level does not include reading the files"
    if is_system_path(root.root_path):
        return "it is a system folder"
    return None


def _outer(root: WatchedRoot, backed_up: list[WatchedRoot]) -> str | None:
    """The name of a backed-up watched folder whose copy takes this one with it."""
    path = Path(root.root_path)
    for other in backed_up:
        outer = Path(other.root_path)
        if other.id == root.id or not path.is_relative_to(outer):
            continue
        gaps = split_subfolder_levels(other.folder_levels)[0]
        if not any(path.is_relative_to(outer / Path(gap)) for gap in gaps):
            return other.name
    return None


async def folder_copies(db: AsyncSession, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every watched folder, with its newest copy at every place."""
    now = now or datetime.now(UTC)
    roots = list(await db.scalars(select(WatchedRoot).order_by(WatchedRoot.name)))
    damaged = await damaged_places(db)
    query = select(AuditLog).where(AuditLog.action_type.in_(BACKUP_ACTIONS))
    if since := await loaded_here_at(db):
        query = query.where(AuditLog.created_at > since)
    rows = list(await db.scalars(query.order_by(AuditLog.created_at.desc())))

    def read() -> list[dict[str, Any]]:  # looks at drives, which may be slow to answer
        backed_up = [r for r in roots if _not_backed_up(r) is None]
        answer = []
        for root in roots:
            why = _not_backed_up(root)
            if why and (outer := _outer(root, backed_up)):
                answer.append(_line(root.name, [], "with_outer", outer))
                continue
            if why:
                answer.append(_line(root.name, [], "not_backed_up", why))
                continue
            folder = Path(root.root_path).expanduser().resolve()
            mark = str(root.id)[:8]
            found: dict[str, _Copy] = {}
            for row in rows:
                copy = _folder_copy(row, folder, mark)
                if copy is not None:
                    found.setdefault(copy.place, copy)
            copies = []
            for copy in found.values():
                kind, gone = _look(copy, folder)
                copies.append(
                    {
                        "kind": kind,
                        "made_at": copy.made_at.isoformat(),
                        "complete": copy.complete,
                        "old": now - copy.made_at > FRESH,
                        "damaged": copy.place in damaged,
                        "gone": gone,
                    }
                )
            answer.append(_line(root.name, copies, verdict(copies), None))
        return answer

    return await asyncio.to_thread(read)


def _line(name: str, copies: list[dict[str, Any]], said: str, note: str | None) -> dict[str, Any]:
    return {"name": name, "copies": copies, "verdict": said, "note": note}
