"""One rule for which folders may be watched: never the app, its data, models or the backup place.

Used when a folder is added (`POST /api/roots`) and at startup, where an unsafe folder that is
already registered pauses itself with an incident instead of being scanned.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import WatchedRoot
from app.move_state import belongs_to_moved_copy
from app.paths import DATA_HOME, PROGRAM_ROOT
from app.services.local_runtime import data_root
from app.services.storage_places import get_backup_target, is_inside

logger = logging.getLogger("solid_engine.folder_guard")


async def protected_places(db: AsyncSession) -> list[Path]:
    """Folders the app must never watch, nor be watched from inside."""
    places = [PROGRAM_ROOT, DATA_HOME, data_root(), Path(settings.models_dir)]
    target = await get_backup_target(db)
    if target:
        places.append(Path(target))
    return [p.expanduser().resolve() for p in places]


def unsafe_folder_reason(folder: Path, protected: list[Path]) -> str | None:
    """None if the folder may be watched; else a plain reason."""
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        return "that folder does not exist"
    if belongs_to_moved_copy(folder):
        return "this folder belongs to a copy of Solid Engine whose data was moved"
    for place in protected:
        if is_inside(folder, place) or is_inside(place, folder):
            return (
                "this folder holds, or sits inside, the app, its database, its models "
                "or the backup place"
            )
    return None


# The app's own folders inside a watched folder: the quarantine, the vault and the like.
_OWN_PREFIX = ".solid_"


def in_own_folder(folder: Path) -> bool:
    return any(part.casefold().startswith(_OWN_PREFIX) for part in folder.parts)


def project_folder_refusal(folder: str, protected: list[Path]) -> str | None:
    """None if files may be moved into this project folder; else a plain reason. The rule for
    watched folders, without asking that the folder exists yet."""
    try:
        path = Path(folder).expanduser().resolve()
    except (OSError, ValueError, RuntimeError):
        return "that is not a folder"
    if in_own_folder(path):
        return "it is one of the app's own folders"
    if any(is_inside(path, place) or is_inside(place, path) for place in protected):
        return (
            "this folder holds, or sits inside, the app, its database, its models "
            "or the backup place"
        )
    return None


async def pause_unsafe_roots(db: AsyncSession) -> list[str]:
    """At startup: pause (not delete) every enabled folder that breaks the rule, and record why."""
    from app.db.models_incidents import IncidentSeverity
    from app.services.incidents import record_incident

    protected = await protected_places(db)
    paused: list[str] = []
    for root in (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all():
        reason = unsafe_folder_reason(Path(root.root_path), protected)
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
        )
        paused.append(str(root.id))
    return paused
