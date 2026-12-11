from __future__ import annotations

import uuid
from datetime import UTC, datetime

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetStatus
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.session import get_db
from app.graph.nodes import parse_uuid_safe
from app.services.incidents import serialize_incident

router = APIRouter(prefix="/api/incidents", tags=["incidents"])


@router.get("")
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
    return [serialize_incident(r) for r in rows]


@router.post("/{incident_id}/resolve")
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
    return serialize_incident(inc)


@router.post("/{incident_id}/retry")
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
                pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
                try:
                    await pool.enqueue_job("extract_and_embed_job", str(asset.id))
                    enqueued = True
                finally:
                    await pool.aclose()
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
