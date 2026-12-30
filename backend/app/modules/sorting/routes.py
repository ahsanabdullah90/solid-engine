from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.answer import Answer
from app.config import settings
from app.db import suggestions
from app.db.models import Asset, LinkTargetType, Project, Suggestion
from app.db.session import get_db
from app.modules.sorting import limits
from app.modules.sorting.workflow import run_file_workflow
from app.services import activity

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


class LimitProposal(Answer):
    """A project's limit that would have done better. Nothing changes until the owner says so."""

    present: float
    proposed: float
    present_right: int
    present_judged: int
    proposed_right: int
    proposed_judged: int


class ProjectAccuracy(Counted):
    project_id: str
    name: str
    auto_limit: float  # in force for this project
    proposal: LimitProposal | None
    no_step_good: bool  # enough answers, and no limit offered would have been right often enough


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


LATER_AFTER = 10  # more judged answers before a proposal turned down is shown again


def _limit_of(project: Project) -> float:
    return max(settings.auto_link_confidence_threshold, project.auto_limit or 0.0)


async def _cloud_answers(db: AsyncSession) -> dict[uuid.UUID, list[tuple[float, bool]]]:
    """Each project's judged cloud-AI answers, as (how sure, right)."""
    rows = await db.execute(
        select(Suggestion.target_id, Suggestion.confidence, Suggestion.outcome).where(
            Suggestion.target_type == LinkTargetType.PROJECT,
            Suggestion.method.in_(limits.CLOUD_METHODS),
            Suggestion.outcome.in_((*suggestions.RIGHT, *suggestions.WRONG)),
        )
    )
    answers: dict[uuid.UUID, list[tuple[float, bool]]] = defaultdict(list)
    for target, confidence, outcome in rows:
        answers[target].append((confidence, outcome in suggestions.RIGHT))
    return answers


def _proposal(project: Project, answers: list[tuple[float, bool]]) -> limits.Proposal | None:
    declined = project.auto_limit_declined
    if declined is not None and len(answers) < declined + LATER_AFTER:
        return None
    general = settings.auto_link_confidence_threshold
    return limits.propose(answers, _limit_of(project), general)


def _shown(proposal: limits.Proposal | None) -> dict | None:
    if proposal is None:
        return None
    return {
        "present": proposal.present,
        "proposed": proposal.proposed,
        "present_right": proposal.at_present.right,
        "present_judged": proposal.at_present.judged,
        "proposed_right": proposal.at_proposed.right,
        "proposed_judged": proposal.at_proposed.judged,
    }


class ProjectLimit(BaseModel):
    limit: float


async def _project(db: AsyncSession, project_id: uuid.UUID) -> Project:
    project = await db.get(Project, project_id, with_for_update=True)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


@router.post("/sorting/projects/{project_id}/limit", status_code=204)
async def apply_project_limit(
    project_id: uuid.UUID, payload: ProjectLimit, db: AsyncSession = Depends(get_db)
) -> None:
    """The owner's yes to a proposed limit. Nothing else sets one."""
    general = settings.auto_link_confidence_threshold
    highest = max(limits.HIGHEST, general)
    if not general <= payload.limit <= highest:
        raise HTTPException(
            status_code=422,
            detail=f"A project's limit is between {general} and {highest}.",
        )
    project = await _project(db, project_id)
    proposal = _proposal(project, (await _cloud_answers(db)).get(project.id, []))
    if proposal is None or proposal.proposed != payload.limit:
        raise HTTPException(
            status_code=409, detail="This is no longer what is proposed. Look at the report again."
        )
    old = _limit_of(project)
    project.auto_limit = None if payload.limit == general else payload.limit
    project.auto_limit_declined = None
    await db.commit()
    await activity.record(
        f"project filing limit changed from {old:.2f} to {payload.limit:.2f}",
        actor="you",
        target_kind="project",
        target_id=str(project_id),
    )


@router.post("/sorting/projects/{project_id}/limit/not-now", status_code=204)
async def turn_down_project_limit(
    project_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> None:
    project = await _project(db, project_id)
    project.auto_limit_declined = len((await _cloud_answers(db)).get(project.id, []))
    await db.commit()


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
    answers = await _cloud_answers(db)
    rows = projects.all()
    found = await db.scalars(select(Project).where(Project.id.in_([r.project_id for r in rows])))
    own = {project.id: project for project in found}
    return {
        **total._asdict(),
        "auto_limit": limit,
        "methods": [row._asdict() for row in methods],
        "projects": [
            {
                **row._asdict(),
                "project_id": str(row.project_id),
                "auto_limit": _limit_of(own[row.project_id]),
                "proposal": _shown(_proposal(own[row.project_id], answers.get(row.project_id, []))),
                "no_step_good": limits.none_good(
                    answers.get(row.project_id, []), settings.auto_link_confidence_threshold
                ),
            }
            for row in rows
        ],
    }
