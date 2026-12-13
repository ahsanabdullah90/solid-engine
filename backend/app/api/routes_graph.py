from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ActionProposal,
    Asset,
    ProposalActionType,
    ProposalStatus,
)
from app.db.session import get_db
from app.graph.workflow import resume_file_workflow, run_file_workflow
from app.services.cost_guard import get_daily_cap_usd, get_today_spend_usd
from app.services.duplicate_compare import check_cloud_diff_privacy, compare_group  # noqa: F401

router = APIRouter(prefix="/api", tags=["langgraph-and-hitl"])


class ProposalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    langgraph_thread_id: str | None
    asset_id: uuid.UUID
    action_type: str
    payload: dict
    reason: str | None
    status: ProposalStatus
    created_at: datetime
    decided_at: datetime | None


class ProposalDecisionRequest(BaseModel):
    approved: bool
    override_destination: str | None = None


class BatchDecisionRequest(BaseModel):
    proposal_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)
    approved: bool


@router.post("/assets/{asset_id}/classify")
async def classify_asset_now(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Run the LangGraph classification workflow on demand for a single asset."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    result = await run_file_workflow(str(asset_id))
    return {
        "asset_id": str(asset_id),
        "final_status": result.get("final_status"),
        "proposal_id": result.get("proposal_id"),
        "classification": result.get("classification"),
    }


@router.get("/proposals", response_model=list[ProposalRead])
async def list_proposals(
    status: ProposalStatus | None = Query(default=ProposalStatus.PROPOSED),
    db: AsyncSession = Depends(get_db),
) -> list[ActionProposal]:
    stmt = select(ActionProposal).order_by(ActionProposal.created_at.desc()).limit(200)
    if status:
        stmt = stmt.where(ActionProposal.status == status)
    return list((await db.scalars(stmt)).all())


@router.post("/proposals/{proposal_id}/decide")
async def decide_proposal(
    proposal_id: uuid.UUID,
    payload: ProposalDecisionRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Resume a paused LangGraph thread with human approval or rejection."""
    proposal = await db.get(ActionProposal, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if proposal.status != ProposalStatus.PROPOSED:
        raise HTTPException(status_code=409, detail=f"Proposal already {proposal.status.value}.")
    if not proposal.langgraph_thread_id:
        raise HTTPException(status_code=400, detail="Proposal has no associated LangGraph thread.")

    result = await resume_file_workflow(
        proposal.langgraph_thread_id,
        {
            "approved": payload.approved,
            "override_destination": payload.override_destination,
        },
    )
    return {"proposal_id": str(proposal_id), "result": result.get("final_status")}


@router.post("/proposals/decide-batch")
async def decide_proposals_batch(
    payload: BatchDecisionRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Approve or reject many proposals at once.

    Approving in bulk covers links only: every move is still approved one at a time.
    """
    done: list[str] = []
    skipped: list[dict] = []
    for pid in dict.fromkeys(payload.proposal_ids):
        proposal = await db.get(ActionProposal, pid)
        if proposal is None or proposal.status != ProposalStatus.PROPOSED:
            skipped.append({"proposal_id": str(pid), "reason": "not waiting for a decision"})
            continue
        if payload.approved and proposal.action_type != ProposalActionType.LINK:
            skipped.append({"proposal_id": str(pid), "reason": "moves are approved one by one"})
            continue
        if not proposal.langgraph_thread_id:
            skipped.append({"proposal_id": str(pid), "reason": "no workflow to resume"})
            continue
        await resume_file_workflow(proposal.langgraph_thread_id, {"approved": payload.approved})
        done.append(str(pid))
        db.expire_all()  # the workflow changed rows through its own session
    return {"decided": len(done), "proposal_ids": done, "skipped": skipped}


@router.post("/duplicates/{group_id}/diff")
async def generate_near_duplicate_diff(
    group_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> dict:
    """Summarise what differs in a duplicate group; falls back level by level, never fails.

    saved -> Claude Haiku (normal files) -> local AI -> plain summary. Private files never
    leave this computer.
    """
    result = await compare_group(db, group_id)
    if result is None:
        raise HTTPException(
            status_code=404, detail="Duplicate group with at least 2 members not found."
        )
    return result


@router.get("/usage/today")
async def get_daily_usage(db: AsyncSession = Depends(get_db)) -> dict:
    spend = await get_today_spend_usd(db)
    cap = await get_daily_cap_usd(db)
    return {
        "today_spend_usd": spend,
        "daily_cap_usd": cap,
        "remaining_usd": max(0.0, round(cap - spend, 6)),
    }
