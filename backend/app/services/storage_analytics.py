from __future__ import annotations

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
    LinkTargetType,
    Project,
    WatchedRoot,
)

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
    "cloud_offload": "Its cloud copy is the other copy, and is not re-checked before a purge.",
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
    """The one rule for what may be purged. Used by both the preview and the purge."""
    if asset.status != AssetStatus.QUARANTINED:
        return "not_quarantined"
    if not _inside_own_quarantine(asset.full_path, root_path):
        return "outside_quarantine_vault"
    age_days = (now - asset.updated_at).days
    if age_days < settings.quarantine_min_age_days:
        return "too_young"
    if "cloud_offload" in Path(asset.full_path).parts:
        return "cloud_copy_not_rechecked"
    return None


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
        rows.append(
            {
                "asset_id": str(aid),
                "filename": asset.filename,
                "size_bytes": asset.size_bytes,
                "only_copy_warning": only_copy_reason(asset.full_path),
                "blocked": purge_block_reason(asset, root.root_path if root else None, now),
            }
        )
    purgeable = [r for r in rows if not r.get("blocked")]
    return {
        "items": rows,
        "purgeable_count": len(purgeable),
        "purgeable_bytes": sum(r["size_bytes"] for r in purgeable),
        "only_copy_count": sum(1 for r in purgeable if r["only_copy_warning"]),
    }


async def purge_quarantined_assets(
    db: AsyncSession,
    *,
    asset_ids: list[uuid.UUID],
    confirm_phrase: str,
) -> dict[str, Any]:
    """Permanently delete explicitly confirmed quarantined files and log immutable purge records."""
    if confirm_phrase != PURGE_CONFIRM_PHRASE:
        raise ValueError(f"Confirmation phrase must equal '{PURGE_CONFIRM_PHRASE}'.")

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
        block = purge_block_reason(asset, root.root_path if root else None, now)
        if block:
            skipped.append({"asset_id": str(aid), "reason": block})
            continue

        fpath = Path(asset.full_path)
        size = asset.size_bytes
        if not fpath.is_file():
            db.add(
                AuditLog(
                    action_type="PURGE_MISSING",
                    source_path=asset.full_path,
                    dest_path=None,
                    sha256_before=asset.sha256,
                    sha256_after=None,
                    details={"asset_id": str(asset.id), "filename": asset.filename},
                    reversible=False,
                )
            )
            asset.status = AssetStatus.ARCHIVED
            missing.append(str(asset.id))
            continue
        fpath.unlink()

        db.add(
            AuditLog(
                action_type="PERMANENT_PURGE",
                source_path=asset.full_path,
                dest_path=None,
                sha256_before=asset.sha256,
                sha256_after=None,
                details={
                    "asset_id": str(asset.id),
                    "filename": asset.filename,
                    "freed_bytes": size,
                },
                reversible=False,
            )
        )
        asset.status = AssetStatus.ARCHIVED
        freed_bytes += size
        purged.append(str(asset.id))

    await db.commit()
    return {"purged": purged, "missing": missing, "skipped": skipped, "freed_bytes": freed_bytes}
