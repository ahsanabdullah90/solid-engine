from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.storage_analytics import (
    get_storage_analytics,
    list_quarantine_queue,
    purge_preview,
    purge_quarantined_assets,
)

router = APIRouter(prefix="/api", tags=["storage-analytics-and-quarantine"])


class PurgeRequest(BaseModel):
    asset_ids: list[uuid.UUID] = Field(..., min_length=1)
    confirm_phrase: str
    # Files whose only-copy warning the owner has seen. Any other possible only copy is left.
    acknowledged_ids: list[uuid.UUID] = Field(default_factory=list)


@router.get("/analytics/storage")
async def storage_analytics(
    cold_days: int = Query(default=90, ge=7, le=3650),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await get_storage_analytics(db, cold_days=cold_days)


@router.get("/quarantine/queue")
async def quarantine_queue(
    retention_days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await list_quarantine_queue(db, retention_days=retention_days)


class PurgePreviewRequest(BaseModel):
    asset_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=500)


@router.post("/quarantine/purge-preview")
async def purge_preview_route(
    payload: PurgePreviewRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """What a purge would delete, with only-copy warnings. Deletes nothing."""
    return await purge_preview(db, payload.asset_ids)


@router.post("/quarantine/purge")
async def purge_quarantine(payload: PurgeRequest, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await purge_quarantined_assets(
            db,
            asset_ids=payload.asset_ids,
            confirm_phrase=payload.confirm_phrase,
            acknowledged_ids=payload.acknowledged_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
