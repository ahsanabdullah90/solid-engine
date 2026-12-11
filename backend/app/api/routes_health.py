from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.health_monitor import evaluate_system_health

router = APIRouter(prefix="/api/health", tags=["project-health-monitor"])


@router.get("/projects")
async def get_project_health_report(
    stale_project_days: int = Query(default=30, ge=1, le=365),
    stale_root_hours: int = Query(default=48, ge=1, le=720),
    backup_mirror_root: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return full project backup health, stale folder checks, and missing-file alerts."""
    return await evaluate_system_health(
        db,
        stale_project_days=stale_project_days,
        stale_root_hours=stale_root_hours,
        backup_mirror_root=backup_mirror_root,
    )
