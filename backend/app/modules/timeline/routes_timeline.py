from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.session import get_db
from app.modules.timeline.timeline import generate_weekly_digest, get_project_timeline

router = APIRouter(prefix="/api", tags=["project-timeline-and-digest"])


class TimelineEvent(Answer):
    timestamp: str
    event_type: str
    title: str
    detail: str
    asset_id: str


class ProjectTimeline(Answer):
    project_id: str
    project_name: str
    days: int
    total_linked_files: int
    events: list[TimelineEvent]


class DigestProject(Answer):
    id: str
    name: str
    recent_files: int


class DigestStats(Answer):
    days: int
    new_assets: int
    new_links: int
    quarantined_count: int
    missing_count: int
    active_projects: list[DigestProject]


class WeeklyDigest(Answer):
    stats: DigestStats
    markdown: str
    ai_recap: str | None


@router.get("/projects/{project_id}/timeline", response_model=ProjectTimeline)
async def project_timeline(
    project_id: uuid.UUID,
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await get_project_timeline(db, project_id, days=days, limit=limit)
    if not result:
        raise HTTPException(status_code=404, detail="Project not found.")
    return result


@router.get("/digest/weekly", response_model=WeeklyDigest)
async def weekly_digest(
    days: int = Query(default=7, ge=1, le=90),
    use_ai_summary: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await generate_weekly_digest(db, days=days, use_ai_summary=use_ai_summary)
