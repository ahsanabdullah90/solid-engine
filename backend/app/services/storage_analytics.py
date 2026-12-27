from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    DuplicateGroup,
    DuplicateMatchType,
    DuplicateMember,
    LinkTargetType,
    Project,
    WatchedRoot,
)
from app.services.hashing import compute_sha256, openable_path
from app.services.module_state import ModuleStateUnreadable, is_on

PURGE_CONFIRM_PHRASE = "PERMANENTLY_PURGE"
ACTIVE_STORAGE_STATUSES = {
    AssetStatus.NEW,
    AssetStatus.INDEXED,
    AssetStatus.LINKED,
    AssetStatus.INBOX,
}


def is_safe_quarantine_path(full_path: str) -> bool:
    """Guard: permanent purge is strictly limited to files inside the quarantine vault directory."""
    parts = Path(full_path).parts
    return settings.quarantine_dir_name in parts


async def get_storage_analytics(db: AsyncSession, *, cold_days: int = 90) -> dict[str, Any]:
    """Compute storage breakdowns by Project, Personal Category, Extension, and largest cold files."""
    # 1. By Project
    proj_rows = (
        await db.execute(
            select(
                Project.id,
                Project.name,
                func.count(Asset.id).label("file_count"),
                func.coalesce(func.sum(Asset.size_bytes), 0).label("total_bytes"),
            )
            .join(
                AssetLink,
                (AssetLink.target_id == Project.id)
                & (AssetLink.target_type == LinkTargetType.PROJECT),
            )
            .join(Asset, Asset.id == AssetLink.asset_id)
            .where(Asset.status.in_(ACTIVE_STORAGE_STATUSES))
            .group_by(Project.id, Project.name)
            .order_by(desc("total_bytes"))
        )
    ).all()

    # 2. By Personal Category
    cat_rows = (
        await db.execute(
            select(
                Category.id,
                Category.name,
                func.count(Asset.id).label("file_count"),
                func.coalesce(func.sum(Asset.size_bytes), 0).label("total_bytes"),
            )
            .join(
                AssetLink,
                (AssetLink.target_id == Category.id)
                & (AssetLink.target_type == LinkTargetType.CATEGORY),
            )
            .join(Asset, Asset.id == AssetLink.asset_id)
            .where(Asset.status.in_(ACTIVE_STORAGE_STATUSES))
            .group_by(Category.id, Category.name)
            .order_by(desc("total_bytes"))
        )
    ).all()

    # 3. Top 10 Extensions
    ext_rows = (
        await db.execute(
            select(
                Asset.ext,
                func.count(Asset.id).label("file_count"),
                func.coalesce(func.sum(Asset.size_bytes), 0).label("total_bytes"),
            )
            .where(Asset.status.in_(ACTIVE_STORAGE_STATUSES))
            .group_by(Asset.ext)
            .order_by(desc("total_bytes"))
            .limit(10)
        )
    ).all()

    # 4. Largest Cold Files (unmodified >= cold_days)
    cold_cutoff = datetime.now(UTC) - timedelta(days=cold_days)
    cold_assets = list(
        (
            await db.scalars(
                select(Asset)
                .where(
                    Asset.status.in_(ACTIVE_STORAGE_STATUSES),
                    Asset.file_modified_at.is_not(None),
                    Asset.file_modified_at <= cold_cutoff,
                )
                .order_by(Asset.size_bytes.desc())
                .limit(20)
            )
        ).all()
    )

    return {
        "by_project": [
            {
                "id": str(r.id),
                "name": r.name,
                "file_count": int(r.file_count),
                "total_bytes": int(r.total_bytes),
            }
            for r in proj_rows
        ],
        "by_category": [
            {
                "id": str(r.id),
                "name": r.name,
                "file_count": int(r.file_count),
                "total_bytes": int(r.total_bytes),
            }
            for r in cat_rows
        ],
        "by_extension": [
            {
                "ext": r.ext or "(none)",
                "file_count": int(r.file_count),
                "total_bytes": int(r.total_bytes),
            }
            for r in ext_rows
        ],
        "cold_files": [
            {
                "asset_id": str(a.id),
                "filename": a.filename,
                "full_path": a.full_path,
                "size_bytes": a.size_bytes,
                "modified_at": a.file_modified_at.isoformat() if a.file_modified_at else None,
            }
            for a in cold_assets
        ],
    }


async def list_quarantine_queue(db: AsyncSession, *, retention_days: int = 30) -> dict[str, Any]:
    """Return quarantined assets with quarantine age and expiry status (never auto-deleted)."""
    now = datetime.now(UTC)
    items = list(
        (
            await db.scalars(
                select(Asset)
                .where(Asset.status == AssetStatus.QUARANTINED)
                .order_by(Asset.updated_at.asc())
            )
        ).all()
    )

    rows: list[dict[str, Any]] = []
    total_bytes = 0
    expired_bytes = 0
    for asset in items:
        age_days = max(0, (now - asset.updated_at).days)
        is_expired = age_days >= retention_days
        total_bytes += asset.size_bytes
        if is_expired:
            expired_bytes += asset.size_bytes
        rows.append(
            {
                "asset_id": str(asset.id),
                "filename": asset.filename,
                "quarantine_path": asset.full_path,
                "size_bytes": asset.size_bytes,
                "age_days": age_days,
                "is_expired": is_expired,
                "quarantined_at": asset.updated_at.isoformat(),
            }
        )

    return {
        "retention_days": retention_days,
        "total_items": len(rows),
        "total_bytes": total_bytes,
        "expired_bytes": expired_bytes,
        "items": rows,
    }


ONLY_COPY_MARKERS = {
    "vault_originals": "The only readable copy of a file sealed in the Personal Vault.",
    "cloud_offload": "Its cloud copy is the other copy. The cloud copy is checked first and the file is left out if it cannot be confirmed.",
}


def only_copy_reason(full_path: str) -> str | None:
    """Why this quarantined file may be the only copy left (shown as a red warning), or None."""
    parts = Path(full_path).parts
    for marker, reason in ONLY_COPY_MARKERS.items():
        if marker in parts:
            return reason
    return None


def _inside_own_quarantine(full_path: str, root_path: str | None) -> bool:
    """The file must sit inside its own watched folder's quarantine (not just any folder named so)."""
    if not root_path:
        return False
    vault = (Path(root_path) / settings.quarantine_dir_name).resolve()
    return Path(full_path).resolve().is_relative_to(vault)


def purge_block_reason(asset: Asset, root_path: str | None, now: datetime) -> str | None:
    """The simple rules for what may be purged. Used by both the preview and the purge."""
    if asset.status != AssetStatus.QUARANTINED:
        return "not_quarantined"
    if not _inside_own_quarantine(asset.full_path, root_path):
        return "outside_quarantine_vault"
    age_days = (now - asset.updated_at).days
    if age_days < settings.quarantine_min_age_days:
        return "too_young"
    return None


async def cloud_copy_verified(db: AsyncSession, asset: Asset) -> tuple[bool, str]:
    """For a cloud-offloaded file: is the cloud copy still the one verified at offload time?"""
    from sqlalchemy import desc

    from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
    from app.services.cloud_reconciliation import fetch_rclone_inventory

    record = await db.scalar(
        select(CloudReconciliationRecord)
        .where(CloudReconciliationRecord.asset_id == asset.id)
        .order_by(desc(CloudReconciliationRecord.reconciled_at))
        .limit(1)
    )
    if record is None or record.state != CloudSyncState.LOCAL_OFFLOADED or not record.remote_path:
        return False, "no offload record"
    if record.offloaded_quarantine_path and Path(record.offloaded_quarantine_path) != Path(
        asset.full_path
    ):
        return False, "the record points to another file"
    parent = Path(record.remote_path.replace("\\", "/")).parent.as_posix()
    try:
        entries = await asyncio.to_thread(
            fetch_rclone_inventory, record.remote_name, "" if parent == "." else parent
        )
    except Exception as exc:
        return False, f"the cloud could not be reached ({exc})"
    name = Path(record.remote_path.replace("\\", "/")).name
    remote = next((e for e in entries if e["filename"] == name), None)
    if remote is None:
        return False, "the cloud copy is gone"
    if record.remote_size_bytes is not None and remote["size_bytes"] != record.remote_size_bytes:
        return False, "the cloud size differs"
    compared = False
    for recorded, actual, label in (
        (record.remote_sha256, remote["sha256_checksum"], "sha256"),
        (record.remote_md5, remote["md5_checksum"], "md5"),
    ):
        if recorded and actual:
            if recorded != actual:
                return False, f"the cloud {label} differs"
            compared = True
    if not (record.remote_sha256 or record.remote_md5):
        return False, "no checksum was recorded to compare"
    if not (remote["sha256_checksum"] or remote["md5_checksum"]):
        return False, "the cloud copy has no checksum to compare"
    if not compared:
        return False, "the recorded and the cloud checksum are of different kinds"
    return True, "the cloud copy matches"


CLOUD_SWITCHED_OFF = "Cloud storage is switched off, so the cloud copy cannot be checked"


async def purge_check(
    db: AsyncSession, asset: Asset, root_path: str | None, now: datetime
) -> str | None:
    """Everything checked before a file is purged: the simple rules, then the cloud copy if offloaded."""
    block = purge_block_reason(asset, root_path, now)
    if block is None and "cloud_offload" in Path(asset.full_path).parts:
        try:
            cloud_on = await is_on(db, "cloud-storage")
        except ModuleStateUnreadable:  # refused, so files already purged in this batch stand
            return "cloud copy not verified: the list of switched-off features cannot be read"
        if not cloud_on:
            return CLOUD_SWITCHED_OFF
        ok, why = await cloud_copy_verified(db, asset)
        if not ok:
            return f"cloud copy not verified: {why}"
    return block


NOT_CONNECTED = "Another copy is on a drive that is not connected, so it cannot be checked."
TWIN_CHANGED = "The other copy has changed or is gone since the last scan."
NEAR_DUPLICATE = (
    "This is a near duplicate: the file that was kept is not the same, "
    "so this may be the only copy of this version."
)
NO_OTHER_COPY = "No other copy of this file was found outside quarantine."
# exFAT keeps file times to 2 seconds, so a time that close to the scanned one is the same.
_MTIME_SLACK_SECONDS = 2.0


def _twin_is_good(
    path: str,
    size: int,
    scanned: datetime | None,
    digest: str | None,
    rehash: bool,
) -> bool:
    """Is this other file really there, outside every quarantine, with the same content?"""
    try:
        real = os.path.realpath(path)  # follows links: a link into quarantine is not a copy
        if settings.quarantine_dir_name in Path(real).parts:
            return False
        file = openable_path(path)
        if not file.is_file():
            return False
        if rehash:
            return compute_sha256(path) == digest
        stat = file.stat()
    except OSError:
        return False
    if stat.st_size != size:
        return False
    return scanned is None or abs(stat.st_mtime - scanned.timestamp()) <= _MTIME_SLACK_SECONDS


async def other_copy_problem(db: AsyncSession, asset: Asset, *, rehash: bool) -> str | None:
    """None when another file with the same content is outside every quarantine and on disk now.

    Otherwise why this quarantined file may be the only copy. `rehash` reads both files again, for
    the moment before a delete; without it the other copy's size and time are compared with the scan.
    """
    digest = asset.sha256
    if rehash:  # what is about to be deleted, not what was recorded
        digest = await asyncio.to_thread(compute_sha256, asset.full_path)
    twins = []
    if digest:
        twins = list(
            (
                await db.scalars(
                    select(Asset).where(
                        Asset.sha256 == digest,
                        Asset.id != asset.id,
                        Asset.status.in_(ACTIVE_STORAGE_STATUSES),
                    )
                )
            ).all()
        )
    not_connected = False
    for twin in twins:
        root = await db.get(WatchedRoot, twin.root_id)
        if root and not await asyncio.to_thread(openable_path(root.root_path).is_dir):
            not_connected = True
            continue
        if await asyncio.to_thread(
            _twin_is_good,
            twin.full_path,
            twin.size_bytes,
            twin.file_modified_at,
            digest,
            rehash,
        ):
            return None
    if not_connected:
        return NOT_CONNECTED
    if twins:
        return TWIN_CHANGED
    near = await db.scalar(
        select(DuplicateGroup.id)
        .join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
        .where(
            DuplicateMember.asset_id == asset.id,
            DuplicateGroup.match_type != DuplicateMatchType.EXACT,
            DuplicateGroup.canonical_asset_id != asset.id,
        )
        .limit(1)
    )
    return NEAR_DUPLICATE if near else NO_OTHER_COPY


async def only_copy_warning(db: AsyncSession, asset: Asset, *, rehash: bool) -> str | None:
    """Why deleting this quarantined file may lose the last copy, or None."""
    return only_copy_reason(asset.full_path) or await other_copy_problem(db, asset, rehash=rehash)


async def purge_preview(db: AsyncSession, asset_ids: list[uuid.UUID]) -> dict[str, Any]:
    """What a purge would do, before anything is deleted: sizes, only-copy warnings, and blocks."""
    now = datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    for aid in asset_ids:
        asset = await db.get(Asset, aid)
        if asset is None:
            rows.append({"asset_id": str(aid), "blocked": "not_quarantined"})
            continue
        root = await db.get(WatchedRoot, asset.root_id)
        blocked = await purge_check(db, asset, root.root_path if root else None, now)
        warning = None if blocked else await only_copy_warning(db, asset, rehash=False)
        rows.append(
            {
                "asset_id": str(aid),
                "filename": asset.filename,
                "size_bytes": asset.size_bytes,
                "only_copy_warning": warning,
                "blocked": blocked,
            }
        )
    purgeable = [r for r in rows if not r.get("blocked")]
    return {
        "items": rows,
        "purgeable_count": len(purgeable),
        "purgeable_bytes": sum(r["size_bytes"] for r in purgeable),
        "only_copy_count": sum(1 for r in purgeable if r["only_copy_warning"]),
    }


def _purge_record(action: str, asset: Asset, details: dict[str, object]) -> AuditLog:
    return AuditLog(
        action_type=action,
        source_path=asset.full_path,
        dest_path=None,
        sha256_before=asset.sha256,
        sha256_after=None,
        details={"asset_id": str(asset.id), "filename": asset.filename, **details},
        reversible=False,
    )


async def purge_quarantined_assets(
    db: AsyncSession,
    *,
    asset_ids: list[uuid.UUID],
    confirm_phrase: str,
    acknowledged_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """Permanently delete explicitly confirmed quarantined files and log immutable purge records.

    A file that may be the only copy is deleted only if its id is in `acknowledged_ids`: the owner
    saw its warning. Each delete is recorded before it happens and again with its result.
    """
    if confirm_phrase != PURGE_CONFIRM_PHRASE:
        raise ValueError(f"Confirmation phrase must equal '{PURGE_CONFIRM_PHRASE}'.")

    seen = set(acknowledged_ids or ())
    purged: list[str] = []
    skipped: list[dict[str, str]] = []
    missing: list[str] = []
    freed_bytes = 0
    now = datetime.now(UTC)

    for aid in asset_ids:
        asset = await db.get(Asset, aid)
        if asset is None:
            skipped.append({"asset_id": str(aid), "reason": "not_quarantined"})
            continue
        root = await db.get(WatchedRoot, asset.root_id)
        block = await purge_check(db, asset, root.root_path if root else None, now)
        if block:
            skipped.append({"asset_id": str(aid), "reason": block})
            continue

        fpath = openable_path(asset.full_path)
        size = asset.size_bytes
        if not fpath.is_file():
            if root and not openable_path(root.root_path).is_dir():
                skipped.append({"asset_id": str(aid), "reason": "its drive is not connected"})
                continue
            db.add(_purge_record("PURGE_MISSING", asset, {}))
            asset.status = AssetStatus.ARCHIVED
            missing.append(str(asset.id))
            await db.commit()
            continue

        if aid not in seen:
            warning = await only_copy_warning(db, asset, rehash=True)
            if warning:
                skipped.append({"asset_id": str(aid), "reason": warning})
                continue

        db.add(_purge_record("PURGE_STARTED", asset, {"freed_bytes": size}))
        await db.commit()
        try:
            fpath.unlink()
        except OSError:
            db.add(_purge_record("PURGE_FAILED", asset, {}))
            await db.commit()
            skipped.append(
                {
                    "asset_id": str(aid),
                    "reason": "it could not be removed; it may be open in another program",
                }
            )
            continue
        db.add(_purge_record("PERMANENT_PURGE", asset, {"freed_bytes": size}))
        asset.status = AssetStatus.ARCHIVED
        await db.commit()
        freed_bytes += size
        purged.append(str(asset.id))

    return {"purged": purged, "missing": missing, "skipped": skipped, "freed_bytes": freed_bytes}
