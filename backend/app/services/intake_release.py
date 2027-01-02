"""One file filed out of an intake folder may stop being private; the owner says so per file.

Such a file keeps belonging to the intake folder, so nothing of it is sent. Releasing it moves
its record to the open folder it now lies in. Nothing moves on disk and nothing is sent here.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.services.cloud_check import content_block_reason, look_into
from app.services.hashing import compute_sha256, is_online_only, openable_path
from app.services.privacy import (
    RELEASED,
    detect_sensitivity,
    folder_forms,
    in_private_folder,
    lies_in,
    linked_to_private_category,
    marked_to_stay,
    revoke_asset_cloud_sends,
)
from app.services.read_result import NOT_THERE, why_file_stays

KEPT_PRIVATE_AGAIN = "INTAKE_KEPT_PRIVATE"

# What a filed intake file's row says: it can be released, the release can be taken back, or it
# stays private.
ALLOW, PRIVATE_AGAIN, KEPT = "allow", "private_again", "kept"


_STILL_HELD = (
    "It stays private: it is, or was, a copy of a private file, "
    "for example one in a private folder or the vault."
)


class Refused(Exception):
    """Said to the owner as it is."""


def _open_folder_of(asset: Asset, roots: list[WatchedRoot]) -> WatchedRoot | None:
    """The watched folder a filed intake file now lies in, if that one allows cloud AI."""
    source = next((r for r in roots if r.id == asset.root_id), None)
    path = Path(asset.full_path)
    if source is None or not source.is_intake or path.is_relative_to(source.root_path):
        return None
    around = [r for r in roots if path.is_relative_to(r.root_path)]
    if not around:
        return None
    # Any private folder that holds it keeps it, not only the innermost one.
    if lies_in(asset.full_path, folder_forms(r.root_path for r in roots if r.local_only)):
        return None
    home = max(around, key=lambda r: len(Path(r.root_path).parts))
    return None if home.is_intake else home


def _seen_private(asset: Asset) -> bool:
    """What the record alone says, without opening the file."""
    return (
        asset.status in NOT_THERE
        or asset.status == AssetStatus.NEW
        or asset.work_level == "list"
        or why_file_stays(asset, asset.sha256) is not None
        or detect_sensitivity(
            asset.full_path, asset.filename, asset.extracted_text_preview or "", False
        )
    )


async def _released(db: AsyncSession, asset_id: uuid.UUID) -> AuditLog | None:
    return await db.scalar(
        select(AuditLog)
        .where(
            AuditLog.action_type == RELEASED,
            AuditLog.reverted_at.is_(None),
            AuditLog.details["asset_id"].astext == str(asset_id),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )


async def offers(db: AsyncSession, assets: list[Asset]) -> dict[uuid.UUID, tuple[str, str]]:
    """(what the row says, the open folder's name) per listed file it says anything about.

    A quick look, without opening any file: the click checks everything again.
    """
    roots = list((await db.scalars(select(WatchedRoot))).all())
    released = {
        (entry.details.get("asset_id"), entry.details.get("to_root_id")): entry.details
        for entry in await db.scalars(
            select(AuditLog).where(AuditLog.action_type == RELEASED, AuditLog.reverted_at.is_(None))
        )
    }
    found: dict[uuid.UUID, tuple[str, str]] = {}
    marked = await marked_to_stay(db, assets)
    for asset in assets:
        if done := released.get((str(asset.id), str(asset.root_id))):
            found[asset.id] = (PRIVATE_AGAIN, done.get("to_folder", ""))
        elif home := _open_folder_of(asset, roots):
            offered = (
                asset.id not in marked
                and not _seen_private(asset)
                and not await linked_to_private_category(db, asset.id)
            )
            found[asset.id] = (ALLOW if offered else KEPT, Path(home.root_path).name)
    return found


async def _locked(db: AsyncSession, asset_id: uuid.UUID) -> Asset:
    asset = await db.scalar(select(Asset).where(Asset.id == asset_id).with_for_update())
    if asset is None:
        raise LookupError(asset_id)
    return asset


async def _why_not_on_disk(asset: Asset) -> str | None:
    """The file must be the one that was read, and nothing in it may look private."""

    def look() -> str | None:
        path = openable_path(asset.full_path)
        try:
            if is_online_only(path.stat()):
                return "the file is only online, so it cannot be looked at"
        except OSError:
            return "the file could not be opened"
        if compute_sha256(path) != asset.sha256:
            return "the file changed since it was read"
        return look_into(str(path))

    return await asyncio.to_thread(look)


async def release(db: AsyncSession, asset_id: uuid.UUID) -> None:
    """Make one filed intake file an ordinary file of the folder it lies in. Commits."""
    asset = await _locked(db, asset_id)
    roots = list((await db.scalars(select(WatchedRoot))).all())
    home = _open_folder_of(asset, roots)
    if home is None:
        raise Refused("This file is not one filed from an intake folder into an open folder.")
    reason = why_file_stays(asset, asset.sha256) or await content_block_reason(db, asset)
    reason = reason or await _why_not_on_disk(asset)
    if reason:
        raise Refused(f"It stays private: {reason}.")
    source = next(r for r in roots if r.id == asset.root_id)
    # A send that waits or was refused while it was private does not go ahead by itself.
    await revoke_asset_cloud_sends(db, asset.id)
    asset.root_id = home.id
    db.add(
        AuditLog(
            action_type=RELEASED,
            source_path=asset.full_path,
            reversible=False,  # taken back on the file's own row, not by a file rollback
            details={
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "from_root_id": str(source.id),
                "to_root_id": str(home.id),
                "from_folder": Path(source.root_path).name,
                "to_folder": Path(home.root_path).name,
            },
        )
    )
    await db.flush()
    # The answer is what every way out will say of the file from now on.
    if await in_private_folder(db, asset):
        await db.rollback()
        raise Refused(_STILL_HELD)
    await db.commit()


async def keep_private_again(db: AsyncSession, asset_id: uuid.UUID) -> None:
    """Give the record back to its intake folder. What was sent cannot be called back. Commits."""
    asset = await _locked(db, asset_id)
    entry = await _released(db, asset_id)
    if entry is None or entry.details.get("to_root_id") != str(asset.root_id):
        raise Refused("This file was not released from an intake folder.")
    source = await db.get(WatchedRoot, uuid.UUID(entry.details["from_root_id"]))
    if source is None or not source.is_intake:
        raise Refused("The intake folder it came from is not watched any more.")
    asset.root_id = source.id
    await revoke_asset_cloud_sends(db, asset.id)
    entry.reverted_at = datetime.now(UTC)
    db.add(
        AuditLog(
            action_type=KEPT_PRIVATE_AGAIN,
            source_path=asset.full_path,
            reversible=False,
            details={
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "to_folder": Path(source.root_path).name,
            },
        )
    )
    await db.commit()
