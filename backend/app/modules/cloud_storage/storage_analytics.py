from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Asset,
    AssetLink,
    Category,
    LinkTargetType,
    Project,
)
from app.services.quarantine_purge import ACTIVE_STORAGE_STATUSES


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
