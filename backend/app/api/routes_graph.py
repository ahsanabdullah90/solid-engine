from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import GroupComparison
from app.db.models import (
    ActionProposal,
    Asset,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import get_db
from app.graph.nodes import allowed_move_roots, is_allowed_move_folder
from app.graph.workflow import resume_file_workflow, run_file_workflow
from app.services import job_queue
from app.services.cost_guard import get_daily_cap_usd, get_today_spend_usd
from app.services.duplicate_compare import check_cloud_diff_privacy, compare_group  # noqa: F401
from app.services.module_state import CLOUD_SEND_MARK, is_on_after_saving, mark_skipped

logger = logging.getLogger("solid_engine.routes_graph")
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
    keep_folder_local: bool = False


class BatchDecisionRequest(BaseModel):
    proposal_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)
    approved: bool


@router.post("/assets/{asset_id}/classify")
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


@router.get("/proposals", response_model=list[ProposalRead])
async def list_proposals(
    status: ProposalStatus | None = Query(default=ProposalStatus.PROPOSED),
    db: AsyncSession = Depends(get_db),
) -> list[ActionProposal]:
    stmt = select(ActionProposal).order_by(ActionProposal.created_at.desc()).limit(200)
    if status:
        stmt = stmt.where(ActionProposal.status == status)
    return list((await db.scalars(stmt)).all())


async def _decide_cloud_send(
    db: AsyncSession, proposal: ActionProposal, approved: bool, keep_folder_local: bool
) -> None:
    """Owner's answer to "send this to Claude?". Nothing is sent before a Send."""
    proposal.status = ProposalStatus.APPROVED if approved else ProposalStatus.REJECTED
    proposal.decided_at = datetime.now(UTC)
    if keep_folder_local and not approved:
        asset = await db.get(Asset, proposal.asset_id)
        root = await db.get(WatchedRoot, asset.root_id) if asset else None
        if root is not None:
            root.local_only = True
    await db.commit()
    # With Sorting off the approval is kept and nothing is queued, so nothing is sent.
    if approved and not await is_on_after_saving(db, "sorting"):
        asset = await db.get(Asset, proposal.asset_id)
        if asset is not None:
            mark_skipped(asset, CLOUD_SEND_MARK)  # queued when Sorting is on again
            await db.commit()
    elif approved:
        try:
            await job_queue.enqueue("classify_asset_job", str(proposal.asset_id))
        except Exception:
            logger.warning("Could not re-queue sorting after a cloud send was approved.")


def _close_if_nothing_ran(proposal: ActionProposal, approved: bool) -> bool:
    """A proposal still open after its workflow was resumed can never run: the workflow ended.

    Close it, so an approval shows under "Sort again" instead of looking done.
    """
    if proposal.status != ProposalStatus.PROPOSED:
        return False
    proposal.status = ProposalStatus.FAILED if approved else ProposalStatus.REJECTED
    proposal.decided_at = datetime.now(UTC)
    return True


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
    if proposal.action_type == ProposalActionType.CLOUD_SEND:
        await _decide_cloud_send(db, proposal, payload.approved, payload.keep_folder_local)
        return {"proposal_id": str(proposal_id), "result": proposal.status.value}
    if not proposal.langgraph_thread_id:
        raise HTTPException(status_code=400, detail="Proposal has no associated LangGraph thread.")

    # Checked before resuming: a refusal inside the workflow would end it, and the owner
    # could not approve again with another folder.
    override = payload.override_destination
    if payload.approved and override:
        allowed = await allowed_move_roots(db)
        if is_allowed_move_folder(str(Path(override).parent), allowed) is None:
            return {"proposal_id": str(proposal_id), "result": "DESTINATION_REFUSED"}

    result = await resume_file_workflow(
        proposal.langgraph_thread_id,
        {"approved": payload.approved, "override_destination": override},
    )
    if result.get("final_status") == "MOVE_FAILED":
        raise HTTPException(status_code=409, detail=result.get("move_error"))
    await db.refresh(proposal)
    if _close_if_nothing_ran(proposal, payload.approved):
        await db.commit()
        outcome = "NOT_CARRIED_OUT" if payload.approved else "REJECTED"
        return {"proposal_id": str(proposal_id), "result": outcome}
    return {"proposal_id": str(proposal_id), "result": result.get("final_status")}


SORT_AGAIN_STATUSES = (ProposalStatus.OUT_OF_DATE, ProposalStatus.EXPIRED, ProposalStatus.FAILED)


@router.post("/proposals/{proposal_id}/sort-again")
async def sort_again(proposal_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Re-run sorting for a file whose proposal went out of date, expired or could not be carried out. Nothing moves by itself."""
    proposal = await db.get(ActionProposal, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if proposal.status not in SORT_AGAIN_STATUSES:
        raise HTTPException(status_code=409, detail=f"Proposal is {proposal.status.value}.")
    try:
        await job_queue.enqueue("classify_asset_job", str(proposal.asset_id))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not queue sorting. Try again.") from exc
    return {"proposal_id": str(proposal_id), "queued": True}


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
        if proposal.action_type == ProposalActionType.CLOUD_SEND:
            await _decide_cloud_send(db, proposal, payload.approved, False)
            done.append(str(pid))
            continue
        if payload.approved and proposal.action_type != ProposalActionType.LINK:
            skipped.append({"proposal_id": str(pid), "reason": "moves are approved one by one"})
            continue
        if not proposal.langgraph_thread_id:
            skipped.append({"proposal_id": str(pid), "reason": "no workflow to resume"})
            continue
        await resume_file_workflow(proposal.langgraph_thread_id, {"approved": payload.approved})
        db.expire_all()  # the workflow changed rows through its own session
        proposal = await db.get(ActionProposal, pid)
        if _close_if_nothing_ran(proposal, payload.approved):
            await db.commit()
        wanted = ProposalStatus.EXECUTED if payload.approved else ProposalStatus.REJECTED
        if proposal.status == wanted:
            done.append(str(pid))
        else:
            skipped.append({"proposal_id": str(pid), "reason": "could not be carried out"})
    return {"decided": len(done), "proposal_ids": done, "skipped": skipped}


@router.post(
    "/duplicates/{group_id}/diff",
    response_model=GroupComparison,
    response_model_exclude_unset=True,
)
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
