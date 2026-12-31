"""The records under a watched folder's old place, for a folder that changed place.

Paths are compared the way the computer that wrote them writes them: whole folder names, and on
Windows without regard to capitals. Audit entries are never rewritten; `present_place` says where
a path they name is now.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog, Project, WatchedRoot
from app.db.models_cloud import CloudReconciliationRecord
from app.db.models_rules import SmartRule
from app.db.models_system import AppSetting
from app.db.models_vault import VaultItem
from app.services.privacy import folder_forms, keep_private_after_move, lies_in, private_folders

# Audit entries that record a watched folder changing place: `source_path` to `dest_path`.
CHANGED_PLACE = ("ROOT_RELOCATED", "ROOT_FOUND_AGAIN")
# Saved places besides the file records. A rule's folder that is not a full path never matches.
_SAVED_PLACES: tuple[tuple[Any, tuple[str, ...]], ...] = (
    (VaultItem, ("original_path", "vault_path", "quarantined_original_path")),
    (Project, ("canonical_folder",)),
    (SmartRule, ("auto_move_folder",)),
    (CloudReconciliationRecord, ("local_path", "offloaded_quarantine_path")),
)
_BATCH = 1000


def is_windows_path(path: str) -> bool:
    return path[1:2] == ":" or path.startswith("\\\\")


def _place(path: str) -> str:
    plain = path.replace("\\", "/") if is_windows_path(path) else path
    return plain.rstrip("/").lower() if is_windows_path(path) else plain.rstrip("/")


def below(path: str, folder: str) -> bool:
    return _place(path).startswith(_place(folder) + "/")


def inside(full_path: str, folder: str) -> PurePosixPath:
    """The place in the folder, whichever way the paths are written."""
    rest = full_path[len(folder.rstrip("\\/")) :].replace("\\", "/")
    return PurePosixPath(rest.lstrip("/"))


def moved(path: str, old: str, new: str) -> str:
    return str(Path(new).joinpath(*inside(path, old).parts))


def under(column: Any, folder: str) -> Any:
    """SQL: the column names something below the folder."""
    start = folder.rstrip("\\/")
    if is_windows_path(folder):
        column, start = func.lower(column), start.lower()
    return or_(
        column.startswith(start + "\\", autoescape=True),
        column.startswith(start + "/", autoescape=True),
    )


@dataclass(frozen=True)
class Records:
    assets: list[tuple[uuid.UUID, str, int | None, str | None, AssetStatus]]
    nested: list[str]  # other watched folders inside it: their files are left for them


async def records_under(db: AsyncSession, root: WatchedRoot) -> Records:
    """The records whose file lies in the folder, whichever watched folder they belong to."""
    old = root.root_path
    others = await db.scalars(select(WatchedRoot.root_path).where(WatchedRoot.id != root.id))
    nested = [other for other in others if below(other, old)]
    rows = await db.execute(
        select(Asset.id, Asset.full_path, Asset.size_bytes, Asset.sha256, Asset.status).where(
            under(Asset.full_path, old)
        )
    )
    assets = [
        (row.id, row.full_path, row.size_bytes, row.sha256, row.status)
        for row in rows
        if not any(below(row.full_path, n) for n in nested)
    ]
    return Records(assets, nested)


async def move_records(db: AsyncSession, root: WatchedRoot, new: str) -> tuple[int, list[str]]:
    """Re-point everything saved under the folder's place: files, sealed items, project and rule
    folders, cloud records. Open proposals stay as they are: the answer refuses them.

    Does not commit, and leaves `root.root_path` to the caller. Returns how many files were
    re-pointed and the watched folders inside, left as they were.
    """
    old = root.root_path
    records = await records_under(db, root)
    places = {asset_id: moved(path, old, new) for asset_id, path, *_ in records.assets}
    ids = list(places)
    # Asked once, not for every file: can a file under this folder be leaving a private one?
    private = await private_folders(db)
    leaving = lies_in(old, private) or any(lies_in(p, folder_forms([old])) for p in private)
    for start in range(0, len(ids), _BATCH):
        part = ids[start : start + _BATCH]
        for asset in await db.scalars(select(Asset).where(Asset.id.in_(part))):
            was = asset.full_path
            asset.full_path = places[asset.id]
            if leaving:
                await keep_private_after_move(db, asset, was, asset.full_path)
        await db.flush()

    def follows(path: str | None) -> bool:
        if not path or not (below(path, old) or _place(path) == _place(old)):
            return False
        return not any(below(path, n) or _place(path) == _place(n) for n in records.nested)

    for model, names in _SAVED_PLACES:
        columns = [getattr(model, name) for name in names]
        saved = or_(*(or_(under(c, old), _is(c, old)) for c in columns))
        for row in await db.scalars(select(model).where(saved)):
            for name in names:
                if follows(path := getattr(row, name)):
                    setattr(row, name, moved(path, old, new))
    return len(places), records.nested


def _is(column: Any, folder: str) -> Any:
    """SQL: the column names the folder itself."""
    if is_windows_path(folder):
        return func.lower(column) == folder.rstrip("\\/").lower()
    return column == folder.rstrip("/")


async def present_place(db: AsyncSession, path: str, since: datetime | None) -> str:
    """Where a path written down at `since` is now, after folders changed place."""
    if since is None:  # a record not yet saved: nothing can have changed place after it
        return path
    changes = await db.execute(
        select(AuditLog.source_path, AuditLog.dest_path, AuditLog.details)
        .where(AuditLog.action_type.in_(CHANGED_PLACE), AuditLog.created_at > since)
        .order_by(AuditLog.created_at)
    )
    for old, new, details in changes:
        stayed = (details or {}).get("nested") or []  # watched folders inside, not moved along
        if old and new and below(path, old) and not any(below(path, n) for n in stayed):
            path = moved(path, old, new)
    return path


async def keep_copies(db: AsyncSession) -> int:
    """How many database copies the owner keeps, so a safety dump removes no more than a backup."""
    row = await db.get(AppSetting, "backup_keep_db_copies")
    return int(row.value) if row is not None and row.value else 14
