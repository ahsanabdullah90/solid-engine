from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.storage_analytics import get_storage_analytics

router = APIRouter(prefix="/api", tags=["storage-analytics-and-quarantine"])


@router.get("/analytics/storage")
async def storage_analytics(
    cold_days: int = Query(default=90, ge=7, le=3650),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await get_storage_analytics(db, cold_days=cold_days)
