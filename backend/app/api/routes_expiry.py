from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset
from app.db.models_expiry import ExpiryStatus, TrackedExpiry
from app.db.session import get_db
from app.services.expiry_tracker import list_upcoming_renewals, scan_asset_for_expiry

router = APIRouter(prefix="/api/expiries", tags=["personal-expiry-tracker"])


class ExpiryCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)
    document_type: str = "OTHER"
    expires_on: date
    asset_id: uuid.UUID | None = None
    reminder_days_before: int = 90


class ExpiryStatusPatch(BaseModel):
    status: ExpiryStatus


@router.get("")
async def get_expiries(
    within_days: int = Query(default=90, ge=1, le=3650),
    include_all: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    return await list_upcoming_renewals(db, within_days=within_days, include_all=include_all)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_expiry(payload: ExpiryCreate, db: AsyncSession = Depends(get_db)) -> dict:
    entry = TrackedExpiry(
        asset_id=payload.asset_id,
        document_type=payload.document_type,
        title=payload.title,
        expires_on=payload.expires_on,
        reminder_days_before=payload.reminder_days_before,
        verified_by_user=True,
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return {"id": str(entry.id), "title": entry.title, "expires_on": entry.expires_on.isoformat()}


@router.post("/scan/{asset_id}")
async def scan_single_asset_expiry(
    asset_id: uuid.UUID,
    use_local_vlm: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
) -> dict:
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    entry = await scan_asset_for_expiry(db, asset, use_local_vlm=use_local_vlm)
    if not entry:
        return {"found": False, "asset_id": str(asset_id)}
    return {
        "found": True,
        "id": str(entry.id),
        "document_type": entry.document_type,
        "expires_on": entry.expires_on.isoformat(),
    }


@router.patch("/{expiry_id}/status")
async def update_expiry_status(
    expiry_id: uuid.UUID,
    payload: ExpiryStatusPatch,
    db: AsyncSession = Depends(get_db),
) -> dict:
    entry = await db.get(TrackedExpiry, expiry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Tracked expiry not found.")
    entry.status = payload.status
    await db.commit()
    return {"id": str(entry.id), "status": entry.status.value}
