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

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.db.models_system import AppSetting
from app.db.models_vault import VaultItem

# Audit entries that record a watched folder changing place: `source_path` to `dest_path`.
CHANGED_PLACE = ("ROOT_RELOCATED", "ROOT_FOUND_AGAIN")
_VAULT_PATHS = ("original_path", "vault_path", "quarantined_original_path")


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


async def move_records(db: AsyncSession, root: WatchedRoot, new: str) -> int:
    """Re-point the files and the sealed items under the folder's place. Does not commit, and
    leaves `root.root_path` to the caller. Returns how many files were re-pointed."""
    old = root.root_path
    records = await records_under(db, root)
    for asset_id, full_path, *_ in records.assets:
        asset = await db.get(Asset, asset_id)
        assert asset is not None  # just listed
        asset.full_path = moved(full_path, old, new)
    items = await db.scalars(
        select(VaultItem).where(or_(*(under(getattr(VaultItem, n), old) for n in _VAULT_PATHS)))
    )
    for item in items:
        for name in _VAULT_PATHS:
            path = getattr(item, name)
            if path and below(path, old) and not any(below(path, n) for n in records.nested):
                setattr(item, name, moved(path, old, new))
    return len(records.assets)


async def present_place(db: AsyncSession, path: str, since: datetime) -> str:
    """Where a path written down at `since` is now, after folders changed place."""
    changes = await db.execute(
        select(AuditLog.source_path, AuditLog.dest_path)
        .where(AuditLog.action_type.in_(CHANGED_PLACE), AuditLog.created_at > since)
        .order_by(AuditLog.created_at)
    )
    for old, new in changes:
        if old and new and below(path, old):
            path = moved(path, old, new)
    return path


async def keep_copies(db: AsyncSession) -> int:
    """How many database copies the owner keeps, so a safety dump removes no more than a backup."""
    row = await db.get(AppSetting, "backup_keep_db_copies")
    return int(row.value) if row is not None and row.value else 14
