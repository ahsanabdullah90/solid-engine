from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.session import get_db
from app.modules.timeline.health import evaluate_system_health

router = APIRouter(prefix="/api/health", tags=["project-health-monitor"])


class HealthAlertRow(Answer):
    severity: str
    code: str
    target_type: str
    target_id: str
    title: str
    detail: str


class ProjectHealthRow(Answer):
    project_id: str
    name: str
    canonical_folder: str | None
    backup_status: str
    is_stale: bool
    days_since_activity: int | None
    linked_assets: int
    missing_assets: int
    notes: list[str]


class AlertCounts(Answer):
    critical: int
    warning: int
    info: int


class MissingFile(Answer):
    asset_id: str
    filename: str
    full_path: str
    missing_since: str | None


class ProjectHealthReport(Answer):
    overall_status: str
    generated_at: str
    alert_counts: AlertCounts
    alerts: list[HealthAlertRow]
    projects: list[ProjectHealthRow]
    missing_files: list[MissingFile]


@router.get("/projects", response_model=ProjectHealthReport)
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
