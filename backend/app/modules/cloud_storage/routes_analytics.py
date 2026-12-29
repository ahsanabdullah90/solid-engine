from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.session import get_db
from app.modules.cloud_storage.storage_analytics import get_storage_analytics

router = APIRouter(prefix="/api", tags=["storage-analytics-and-quarantine"])


# The models sit here: this route belongs to a feature module, which may not import app.api.schemas.
class NamedUsage(Answer):
    id: str
    name: str
    file_count: int
    total_bytes: int


class ExtensionUsage(Answer):
    ext: str
    file_count: int
    total_bytes: int


class ColdFile(Answer):
    asset_id: str
    filename: str
    full_path: str
    size_bytes: int
    modified_at: str | None


class StorageAnalytics(Answer):
    by_project: list[NamedUsage]
    by_category: list[NamedUsage]
    by_extension: list[ExtensionUsage]
    cold_files: list[ColdFile]


@router.get("/analytics/storage", response_model=StorageAnalytics)
async def storage_analytics(
    cold_days: int = Query(default=90, ge=7, le=3650),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await get_storage_analytics(db, cold_days=cold_days)
