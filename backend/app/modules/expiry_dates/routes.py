from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import Asset
from app.db.models_expiry import ExpiryStatus, TrackedExpiry
from app.db.session import get_db
from app.modules.expiry_dates.tracker import detect_expiry_for_asset, list_upcoming_renewals

router = APIRouter(prefix="/api/expiries", tags=["personal-expiry-tracker"])


class ExpiryCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)
    document_type: str = "OTHER"
    expires_on: date
    asset_id: uuid.UUID | None = None
    reminder_days_before: int = Field(default=90, ge=0, le=3650)


class ExpiryCorrection(BaseModel):
    expires_on: date | None = None
    title: str | None = Field(default=None, min_length=1, max_length=256)
    document_type: str | None = Field(default=None, min_length=1, max_length=64)
    reminder_days_before: int | None = Field(default=None, ge=0, le=3650)


class ExpiryStatusPatch(BaseModel):
    status: ExpiryStatus


class RenewalRow(Answer):
    id: str
    asset_id: str | None
    document_type: str
    title: str
    expires_on: str
    days_remaining: int
    urgency: str
    snippet: str | None
    verified_by_user: bool
    reminder_days_before: int


class ExpiryCreated(Answer):
    id: str
    title: str
    expires_on: str


class ExpiryScan(Answer):
    found: bool
    method: str | None
    asset_id: str | None = None  # when nothing was found
    id: str | None = None
    document_type: str | None = None
    expires_on: str | None = None


class ExpiryCorrected(Answer):
    id: str
    title: str
    document_type: str
    expires_on: str
    reminder_days_before: int
    verified_by_user: bool


class ExpiryStatusChanged(Answer):
    id: str
    status: str


@router.get("", response_model=list[RenewalRow])
async def get_expiries(
    within_days: int = Query(default=90, ge=1, le=3650),
    include_all: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    return await list_upcoming_renewals(db, within_days=within_days, include_all=include_all)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ExpiryCreated)
async def create_expiry(payload: ExpiryCreate, db: AsyncSession = Depends(get_db)) -> dict:
    if payload.asset_id and not await db.get(Asset, payload.asset_id):
        raise HTTPException(status_code=404, detail="Asset not found.")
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


@router.post("/scan/{asset_id}", response_model=ExpiryScan, response_model_exclude_unset=True)
async def scan_single_asset_expiry(
    asset_id: uuid.UUID,
    use_ai: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
) -> dict:
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    outcome = await detect_expiry_for_asset(db, asset, background=False, use_ai=use_ai)
    if not outcome.entry:
        return {"found": False, "asset_id": str(asset_id), "method": outcome.method}
    return {
        "found": True,
        "id": str(outcome.entry.id),
        "document_type": outcome.entry.document_type,
        "expires_on": outcome.entry.expires_on.isoformat(),
        "method": outcome.method,
    }


@router.patch("/{expiry_id}", response_model=ExpiryCorrected)
async def correct_expiry(
    expiry_id: uuid.UUID,
    payload: ExpiryCorrection,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Correct a found date. Marks the row as checked by the user so scans never overwrite it."""
    entry = await db.get(TrackedExpiry, expiry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Tracked expiry not found.")
    changes = payload.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(entry, field, value)
    entry.verified_by_user = True
    await db.commit()
    await db.refresh(entry)
    return {
        "id": str(entry.id),
        "title": entry.title,
        "document_type": entry.document_type,
        "expires_on": entry.expires_on.isoformat(),
        "reminder_days_before": entry.reminder_days_before,
        "verified_by_user": entry.verified_by_user,
    }


@router.patch("/{expiry_id}/status", response_model=ExpiryStatusChanged)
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
