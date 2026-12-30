from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.answer import Answer
from app.config import settings
from app.db import suggestions
from app.db.models import Asset, LinkTargetType, Project, Suggestion
from app.db.session import get_db
from app.modules.sorting.workflow import run_file_workflow

router = APIRouter(prefix="/api", tags=["langgraph-and-hitl"])


class ClassifyResult(Answer):
    asset_id: str
    final_status: str | None
    proposal_id: str | None
    classification: dict[str, Any] | None


@router.post("/assets/{asset_id}/classify", response_model=ClassifyResult)
async def classify_asset_now(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Run the LangGraph classification workflow on demand for a single asset."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    # End this request's transaction first: on a new install the workflow creates its tables
    # with indexes built CONCURRENTLY, which waits for every open transaction, this one too.
    await db.commit()
    result = await run_file_workflow(str(asset_id))
    return {
        "asset_id": str(asset_id),
        "final_status": result.get("final_status"),
        "proposal_id": result.get("proposal_id"),
        "classification": result.get("classification"),
    }


class Counted(Answer):
    """Suggestions by what the owner made of them. One nobody has judged counts neither way."""

    right: int
    wrong: int
    not_judged: int


class MethodAccuracy(Counted):
    method: str
    sure: bool  # at or above the limit for automatic filing


class ProjectAccuracy(Counted):
    project_id: str
    name: str


class AccuracyReport(Counted):
    auto_limit: float
    methods: list[MethodAccuracy]
    projects: list[ProjectAccuracy]


def _counts() -> list[ColumnElement[int]]:
    judged = (*suggestions.RIGHT, *suggestions.WRONG)
    return [
        func.count(case((Suggestion.outcome.in_(suggestions.RIGHT), 1))).label("right"),
        func.count(case((Suggestion.outcome.in_(suggestions.WRONG), 1))).label("wrong"),
        func.count(
            case((Suggestion.outcome.is_(None) | Suggestion.outcome.not_in(judged), 1))
        ).label("not_judged"),
    ]


@router.get("/sorting/accuracy", response_model=AccuracyReport)
async def sorting_accuracy(db: AsyncSession = Depends(get_db)) -> dict:
    """How often sorting was right, counted on this computer from the owner's own answers."""
    limit = settings.auto_link_confidence_threshold
    sure = (Suggestion.confidence >= limit).label("sure")
    methods = await db.execute(
        select(Suggestion.method, sure, *_counts())
        .group_by(Suggestion.method, sure)
        .order_by(Suggestion.method, sure.desc())
    )
    projects = await db.execute(
        select(Project.id.label("project_id"), Project.name, *_counts())
        .join(Suggestion, Suggestion.target_id == Project.id)
        .where(Suggestion.target_type == LinkTargetType.PROJECT)
        .group_by(Project.id)
        .order_by(Project.name)
    )
    total = (await db.execute(select(*_counts()))).one()
    return {
        **total._asdict(),
        "auto_limit": limit,
        "methods": [row._asdict() for row in methods],
        "projects": [{**row._asdict(), "project_id": str(row.project_id)} for row in projects],
    }
