from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.ids import parse_uuid_safe
from app.db.models import Asset, AssetStatus
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.session import get_db
from app.services import job_queue
from app.services.incidents import private_names, serialize_incident

router = APIRouter(prefix="/api/incidents", tags=["incidents"])


class SharedIncident(Answer):
    """The same text made to be copied out: no folders or private numbers."""

    message: str
    traceback: str | None
    context: dict


class Incident(Answer):
    id: str
    service: str
    severity: str
    error_code: str
    message: str
    traceback: str | None
    context: dict
    retry_count: int
    created_at: str | None
    resolved_at: str | None
    shared: SharedIncident


class IncidentRetry(Answer):
    incident_id: str
    status: str
    asset_id: str | None
    enqueued: bool


@router.get("", response_model=list[Incident])
async def list_incidents(
    unresolved: bool = True,
    severity: IncidentSeverity | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """List recorded system incidents ordered newest-first."""
    stmt = select(SystemIncident).order_by(SystemIncident.created_at.desc()).limit(limit)
    if unresolved:
        stmt = stmt.where(SystemIncident.resolved_at.is_(None))
    if severity is not None:
        stmt = stmt.where(SystemIncident.severity == severity)
    rows = list((await db.scalars(stmt)).all())
    names = await private_names(db)
    return [serialize_incident(r, names) for r in rows]


@router.post("/{incident_id}/resolve", response_model=Incident)
async def resolve_incident(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Mark an incident resolved so its alert clears from the Control Center."""
    inc = await db.get(SystemIncident, incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found.")
    if inc.resolved_at is None:
        inc.resolved_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(inc)
    return serialize_incident(inc, await private_names(db))


@router.post("/{incident_id}/retry", response_model=IncidentRetry)
async def retry_incident(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Safely re-queue a failed asset from ERROR back into indexing and resolve the incident."""
    inc = await db.get(SystemIncident, incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found.")

    asset_uuid = parse_uuid_safe((inc.context or {}).get("asset_id"))
    enqueued = False
    if asset_uuid is not None:
        asset = await db.get(Asset, asset_uuid)
        if asset:
            asset.status = AssetStatus.NEW
            await db.commit()
            try:
                # The reading round reads every waiting file, one round at a time, so a
                # retry gives one reading and not two.
                await job_queue.enqueue("read_new_files_job")
                enqueued = True
            except Exception:
                enqueued = False

    inc.resolved_at = datetime.now(UTC)
    await db.commit()
    return {
        "incident_id": str(inc.id),
        "status": "retried",
        "asset_id": str(asset_uuid) if asset_uuid else None,
        "enqueued": enqueued,
    }
