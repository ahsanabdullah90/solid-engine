"""One rule for which folders may be watched: never the app, its data, models or the backup place.

Used when a folder is added (`POST /api/roots`) and at startup, where an unsafe folder that is
already registered pauses itself with an incident instead of being scanned.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.move_state import belongs_to_moved_copy
from app.paths import DATA_HOME, PROGRAM_ROOT
from app.services.local_runtime import data_root
from app.services.storage_places import full_path, get_backup_target, is_inside

logger = logging.getLogger("solid_engine.folder_guard")

_NOT_THERE = "that folder does not exist"


_OWN_BACKUP_FOLDER = "Choose a folder of its own for backups, for example one named Backups."


def app_places() -> list[Path]:
    """The app, its data, its database and its models."""
    return [PROGRAM_ROOT, DATA_HOME, data_root(), Path(settings.models_dir)]


def backup_place_refusal(place: Path, roots: Iterable[WatchedRoot]) -> str | None:
    """None if backups may go into this folder; else plain words. Every watched folder counts,
    also a paused one: one that shares a folder with the backups is paused at the next start."""
    for root in roots:
        folder = Path(root.root_path)
        if is_inside(place, folder):
            return (
                f"That folder is inside the watched folder '{root.name}'. "
                "Backups must live somewhere that is not watched."
            )
        if is_inside(folder, place):
            return f"That folder holds the watched folder '{root.name}'. {_OWN_BACKUP_FOLDER}"
    if any(is_inside(place, p) or is_inside(p.expanduser(), place) for p in app_places()):
        return (
            "That folder holds, or sits inside, the app, its database or its models. "
            f"{_OWN_BACKUP_FOLDER}"
        )
    return None


async def protected_places(db: AsyncSession) -> list[Path]:
    """Folders the app must never watch, nor be watched from inside."""
    places = app_places()
    target = await get_backup_target(db)
    if target:
        places.append(Path(target))
    return [p.expanduser().resolve() for p in places]


def unsafe_folder_reason(folder: Path, protected: list[Path]) -> str | None:
    """None if the folder may be watched; else a plain reason."""
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        return _NOT_THERE
    if belongs_to_moved_copy(folder):
        return "this folder belongs to a copy of Solid Engine whose data was moved"
    if _shares(folder, protected):
        return _SHARED
    return None


_SHARED = "this folder holds, or sits inside, the app, its database, its models or the backup place"


def _shares(folder: Path, places: list[Path]) -> bool:
    return any(is_inside(folder, place) or is_inside(place, folder) for place in places)


async def _name_backup_place(db: AsyncSession, folder: Path, reason: str) -> str:
    """The general reason, or the backup place by name when it is what stands in the way."""
    target = await get_backup_target(db)
    if reason == _SHARED and target and _shares(folder.expanduser(), [Path(target).expanduser()]):
        return (
            "the backup place chosen on the Backups page holds this folder, or lies inside it. "
            "Choose a folder of its own for backups"
        )
    return reason


async def watch_refusal(db: AsyncSession, folder: Path) -> str | None:
    """`unsafe_folder_reason` with the places of this install."""
    reason = unsafe_folder_reason(folder, await protected_places(db))
    return await _name_backup_place(db, folder, reason) if reason else None


async def switch_on_refusal(db: AsyncSession, folder: Path) -> str | None:
    """For a registered folder that is switched on again. One that is away now may be switched
    on; one that shares a folder with the app or the backups may not."""
    protected = await protected_places(db)
    reason = await asyncio.to_thread(unsafe_folder_reason, folder, protected)
    if reason == _NOT_THERE:
        reason = _SHARED if await asyncio.to_thread(_shares, folder, protected) else None
    return await _name_backup_place(db, folder, reason) if reason else None


# The app's own folders inside a watched folder: the quarantine, the vault and the like.
_OWN_PREFIX = ".solid_"


def in_own_folder(folder: Path) -> bool:
    return any(part.casefold().startswith(_OWN_PREFIX) for part in folder.parts)


def project_folder_refusal(folder: str, protected: list[Path]) -> str | None:
    """None if files may be moved into this project folder; else a plain reason. The rule for
    watched folders, without asking that the folder exists yet."""
    path = full_path(folder)
    if path is None:
        return "it is not a full folder path"
    if in_own_folder(path):
        return "it is one of the app's own folders"
    if _shares(path, protected):
        return _SHARED
    return None


async def paused_as_away(db: AsyncSession) -> dict[str, SystemIncident]:
    """Folders an earlier start switched off only because they were not there, by folder id."""
    found = await db.scalars(
        select(SystemIncident).where(
            SystemIncident.error_code == "ROOT_UNSAFE_PAUSED",
            SystemIncident.resolved_at.is_(None),
            SystemIncident.message.contains(_NOT_THERE),
        )
    )
    return {str(incident.context.get("root_id")): incident for incident in found}


async def pause_unsafe_roots(db: AsyncSession) -> list[str]:
    """At startup: pause (not delete) every enabled folder that breaks the rule, and record why."""
    from app.services.incidents import record_incident

    paused: list[str] = []
    for root in (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all():
        # A folder that is only away (a drive not plugged in) stays on.
        reason = await switch_on_refusal(db, Path(root.root_path))
        if reason is None:
            continue
        root.enabled = False
        await db.commit()
        await record_incident(
            service="api",
            severity=IncidentSeverity.ERROR,
            error_code="ROOT_UNSAFE_PAUSED",
            message=f"Folder '{root.name}' was paused because {reason}. Nothing in it was changed.",
            context={"root_id": str(root.id), "root_path": root.root_path},
            names=[root.name],
        )
        paused.append(str(root.id))
    return paused
