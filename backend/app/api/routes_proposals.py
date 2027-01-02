"""Waiting approvals: list them, answer them, sort again. Always on, so no switch strands one.

Sorting again is the exception: it is refused while Sorting is off.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db import suggestions
from app.db.models import (
    ActionProposal,
    Asset,
    MoveSet,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import get_db
from app.modules.sorting.workflow import resume_file_workflow
from app.services import job_queue
from app.services.approvals import (
    destination_refused,
    is_name_taken,
    proposal_is_stale,
)
from app.services.hashing import openable_path
from app.services.module_state import (
    CLOUD_SEND_MARK,
    clear_skipped,
    is_on_after_saving,
    mark_skipped,
)
from app.services.move_sets import (
    SetRefused,
    build_move_set,
    latest_move_set,
    read_move_set,
    run_set,
    run_undo,
    take_set,
    take_undo,
)
from app.services.privacy import (
    in_private_folder,
    in_private_place,
    revoke_cloud_sends,
    revoke_file_sends,
)
from app.services.workload import WorkLevel, file_level, root_folder_level

logger = logging.getLogger("solid_engine.routes_proposals")
router = APIRouter(prefix="/api", tags=["langgraph-and-hitl"])


class ProposalRead(Answer):
    model_config = ConfigDict(from_attributes=True, extra="allow")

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


class ProposalDecision(Answer):
    proposal_id: str
    # EXECUTED, REJECTED, APPROVED, OUT_OF_DATE, DESTINATION_REFUSED, NAME_TAKEN, NOT_CARRIED_OUT
    result: str | None


class SortAgainQueued(Answer):
    proposal_id: str
    queued: bool


class SkippedProposal(Answer):
    proposal_id: str
    reason: str


class BatchDecision(Answer):
    decided: int
    proposal_ids: list[str]
    skipped: list[SkippedProposal]


@router.get("/proposals", response_model=list[ProposalRead])
async def list_proposals(
    status: ProposalStatus | None = Query(default=ProposalStatus.PROPOSED),
    db: AsyncSession = Depends(get_db),
) -> list[ActionProposal]:
    stmt = select(ActionProposal).order_by(ActionProposal.created_at.desc()).limit(200)
    if status:
        stmt = stmt.where(ActionProposal.status == status)
    return list((await db.scalars(stmt)).all())


PRIVATE_FOLDER = "This file's folder is private, so it is not sent."
PRIVATE_COPY = (
    "It is, or was, a copy of a private file, for example one in a private folder or the "
    "vault, so it is not sent."
)


async def _decide_cloud_send(
    db: AsyncSession, proposal: ActionProposal, approved: bool, keep_folder_local: bool
) -> str | None:
    """Record the answer to "may this be sent?". None when it was taken, else why it was not.

    Taken in one statement, so of two answers given at the same moment only one "yes" can count,
    and a "no" wins over a "yes" whichever arrives first.
    """
    if approved:
        asset = await db.get(Asset, proposal.asset_id)
        if asset is not None and await in_private_folder(db, asset):
            # The whole folder's sends only if that folder is itself private.
            root = await db.get(WatchedRoot, asset.root_id)
            if root is not None and root.local_only:
                await revoke_cloud_sends(db, root.id)
            else:
                await revoke_file_sends(db, asset.id)
            proposal.status = ProposalStatus.REJECTED
            proposal.decided_at = datetime.now(UTC)
            await db.commit()
            return PRIVATE_FOLDER if await in_private_place(db, asset) else PRIVATE_COPY
    # A file changed since the question: this "yes" does not count, and the answer says so. The
    # sort that follows asks again. One that cannot be reached now keeps the approval.
    changed = False
    if approved and (asset := await db.get(Asset, proposal.asset_id)) is not None:
        there = await asyncio.to_thread(openable_path(asset.full_path).is_file)
        asked = proposal.payload.get("file_sha256")  # none: an old question, the sort judges it
        changed = bool(asked) and there and await proposal_is_stale(proposal, asset)
    answer = ProposalStatus.APPROVED if approved else ProposalStatus.REJECTED
    open_to = [ProposalStatus.PROPOSED]
    if not approved:
        open_to.append(ProposalStatus.APPROVED)  # a "yes" given at the same moment
    taken = await db.execute(
        update(ActionProposal)
        .where(ActionProposal.id == proposal.id, ActionProposal.status.in_(open_to))
        .values(
            status=ProposalStatus.OUT_OF_DATE if changed else answer,
            decided_at=datetime.now(UTC),
        )
    )
    if not getattr(taken, "rowcount", 0):
        return ALREADY_DECIDED
    await db.refresh(proposal)
    if not approved:
        asset = await db.get(Asset, proposal.asset_id, populate_existing=True)
        if asset is not None:
            clear_skipped(asset, CLOUD_SEND_MARK)
    if keep_folder_local and not approved:
        asset = await db.get(Asset, proposal.asset_id)
        root = await db.get(WatchedRoot, asset.root_id) if asset else None
        if root is not None:
            root.local_only = True
            await revoke_cloud_sends(db, root.id)
    if approved:
        # Kept on the file until the sort has run: if the queued job is lost, the catch-up
        # queues it again.
        asset = await db.get(Asset, proposal.asset_id)
        if asset is not None:
            mark_skipped(asset, CLOUD_SEND_MARK)
    await db.commit()
    # With Sorting off the approval is kept and nothing is queued, so nothing is sent.
    if approved and await is_on_after_saving(db, "sorting"):
        try:
            await job_queue.enqueue(
                "classify_asset_job",
                str(proposal.asset_id),
                job_id=job_queue.owed_sort_id(proposal.asset_id),
            )
        except Exception:
            logger.warning("Could not queue sorting yet; the catch-up will.")
    return None


def _close_if_nothing_ran(proposal: ActionProposal, approved: bool) -> bool:
    """A proposal still open after its workflow was resumed can never run: the workflow ended.

    Close it, so an approval shows under "Sort again" instead of looking done.
    """
    if proposal.status != ProposalStatus.PROPOSED:
        return False
    proposal.status = ProposalStatus.FAILED if approved else ProposalStatus.REJECTED
    proposal.decided_at = datetime.now(UTC)
    return True


async def _keep_answer(db: AsyncSession, proposal: ActionProposal) -> None:
    """A "no" given after the workflow ended still counts against the suggestion."""
    if proposal.status == ProposalStatus.REJECTED:
        await suggestions.answered(db, proposal, suggestions.REJECTED)


@router.post("/proposals/{proposal_id}/decide", response_model=ProposalDecision)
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
        refused = await _decide_cloud_send(
            db, proposal, payload.approved, payload.keep_folder_local
        )
        if refused:
            raise HTTPException(status_code=409, detail=refused)
        return {"proposal_id": str(proposal_id), "result": proposal.status.value}
    if not proposal.langgraph_thread_id:
        raise HTTPException(status_code=400, detail="Proposal has no associated LangGraph thread.")

    # Checked before resuming: a refusal inside the workflow would end it, and the owner
    # could not approve again with another folder.
    override = payload.override_destination
    if payload.approved and await destination_refused(db, proposal, override):
        return {"proposal_id": str(proposal_id), "result": "DESTINATION_REFUSED"}
    # Also before resuming, so the proposal stays open and another name can be typed.
    if payload.approved and proposal.action_type == ProposalActionType.MOVE:
        destination = override or proposal.payload.get("destination_path")
        asset = await db.get(Asset, proposal.asset_id)
        if destination and asset and is_name_taken(destination, asset.full_path):
            return {"proposal_id": str(proposal_id), "result": "NAME_TAKEN"}

    result = await resume_file_workflow(
        proposal.langgraph_thread_id,
        {"approved": payload.approved, "override_destination": override},
    )
    if result.get("final_status") in ("MOVE_FAILED", "MOVE_UNCHECKED"):
        raise HTTPException(status_code=409, detail=result.get("move_error"))
    if result.get("final_status") == "ALREADY_DECIDED":
        raise HTTPException(status_code=409, detail=ALREADY_DECIDED)
    await db.refresh(proposal)
    if _close_if_nothing_ran(proposal, payload.approved):
        await _keep_answer(db, proposal)
        await db.commit()
        outcome = "NOT_CARRIED_OUT" if payload.approved else "REJECTED"
        return {"proposal_id": str(proposal_id), "result": outcome}
    return {"proposal_id": str(proposal_id), "result": result.get("final_status")}


ALREADY_DECIDED = "This was already decided."
LIST_OUT_OF_DATE = "This list is out of date. Load it again."


class MoveLineRead(Answer):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    proposal_id: uuid.UUID
    source_path: str
    destination: str
    size_bytes: int | None
    # Approving the move also files the file under this.
    target_type: str | None
    target_name: str | None
    target_private: bool  # its name stays on this computer
    # Why it cannot be ticked: FILE_MISSING, FILE_CHANGED, FILE_NOT_READABLE,
    # DESTINATION_NOT_ALLOWED, ALREADY_THERE, DESTINATION_EXISTS, SAME_DESTINATION, TARGET_GONE
    note: str | None
    ticked: bool
    # Once answered: MOVED, CHANGED (why is in `detail`), FAILED, NOT_STARTED or UNCHECKED.
    result: str | None
    detail: str | None
    # Once undone with its list: UNDONE, or LEFT (why is in `undo_detail`).
    undo_result: str | None
    undo_detail: str | None


class MoveSetDecision(BaseModel):
    fingerprint: str
    line_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=500)


class MoveSetRead(Answer):
    id: uuid.UUID
    status: str  # OPEN, RUNNING, DONE, REFUSED (nothing moved), STOPPED, UNDOING or UNDONE
    detail: str | None
    fingerprint: str
    created_at: datetime
    lines: list[MoveLineRead]
    left_out: int


def _move_set(move_set: MoveSet) -> dict:
    return {
        "id": move_set.id,
        "status": move_set.status,
        "detail": move_set.detail,
        "fingerprint": move_set.fingerprint,
        "created_at": move_set.created_at,
        "lines": move_set.lines,
        "left_out": move_set.waiting - len(move_set.lines),
    }


@router.post("/move-sets", response_model=MoveSetRead)
async def create_move_set(db: AsyncSession = Depends(get_db)) -> dict:
    """List the waiting moves to approve together. Nothing moves."""
    return _move_set(await build_move_set(db))


@router.get("/move-sets/latest", response_model=MoveSetRead | None)
async def get_latest_move_set(db: AsyncSession = Depends(get_db)) -> dict | None:
    """The newest answered list, for a screen that was reloaded."""
    move_set = await latest_move_set(db)
    return _move_set(move_set) if move_set else None


@router.get("/move-sets/{set_id}", response_model=MoveSetRead)
async def get_move_set(set_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    move_set = await read_move_set(db, set_id)
    if move_set is None:
        raise HTTPException(status_code=404, detail=LIST_OUT_OF_DATE)
    return _move_set(move_set)


@router.post("/move-sets/{set_id}/decide", response_model=MoveSetRead)
async def decide_move_set(
    set_id: uuid.UUID,
    payload: MoveSetDecision,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Approve the ticked moves of a list, once. Answers at once; read the list for progress."""
    try:
        move_set = await take_set(db, set_id, payload.fingerprint, payload.line_ids)
    except SetRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background.add_task(run_set, set_id)
    return _move_set(move_set)


@router.post("/move-sets/{set_id}/undo", response_model=MoveSetRead)
async def undo_move_set(
    set_id: uuid.UUID, background: BackgroundTasks, db: AsyncSession = Depends(get_db)
) -> dict:
    """Put a list's moved files back, the last first. Read the list for progress."""
    try:
        move_set = await take_undo(db, set_id)
    except SetRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background.add_task(run_undo, set_id)
    return _move_set(move_set)


SORT_AGAIN_STATUSES = (ProposalStatus.OUT_OF_DATE, ProposalStatus.EXPIRED, ProposalStatus.FAILED)


async def _queue_sort_again(proposal: ActionProposal) -> bool:
    """False if a sort of the file is already waiting or running."""
    asset_id = str(proposal.asset_id)
    pool = await job_queue.connect()
    try:
        if asset_id in await job_queue.waiting_arguments(pool, "classify_asset_job"):
            return False
        job_id = f"sort-again:{proposal.id}"
        if await pool.enqueue_job("classify_asset_job", asset_id, _job_id=job_id):
            return True
        # Refused: the same press twice at once, or a finished job's result still holds the name.
        if asset_id in await job_queue.waiting_arguments(pool, "classify_asset_job"):
            return False
        await pool.enqueue_job("classify_asset_job", asset_id)
        return True
    finally:
        await pool.aclose()


@router.post("/proposals/{proposal_id}/sort-again", response_model=SortAgainQueued)
async def sort_again(proposal_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Re-run sorting for a file whose proposal went out of date, expired or could not be carried out. Nothing moves by itself."""
    proposal = await db.get(ActionProposal, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if proposal.status not in SORT_AGAIN_STATUSES:
        raise HTTPException(status_code=409, detail=f"Proposal is {proposal.status.value}.")
    asset = await db.get(Asset, proposal.asset_id)
    root = await db.get(WatchedRoot, asset.root_id) if asset else None
    if asset is not None and root is not None:
        path = Path(asset.full_path)
        level = file_level(root_folder_level(root, path.parent), path, asset.size_bytes)
        if level != WorkLevel.FULL:
            raise HTTPException(status_code=409, detail="This folder is no longer sorted by AI.")
    try:
        queued = await _queue_sort_again(proposal)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not queue sorting. Try again.") from exc
    if not queued:
        raise HTTPException(status_code=409, detail="This file is already waiting to be sorted.")
    return {"proposal_id": str(proposal_id), "queued": True}


@router.post("/proposals/decide-batch", response_model=BatchDecision)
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
            refused = await _decide_cloud_send(db, proposal, payload.approved, False)
            if refused:
                skipped.append({"proposal_id": str(pid), "reason": refused})
            else:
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
            await _keep_answer(db, proposal)
            await db.commit()
        wanted = ProposalStatus.EXECUTED if payload.approved else ProposalStatus.REJECTED
        if proposal.status == wanted:
            done.append(str(pid))
        else:
            skipped.append({"proposal_id": str(pid), "reason": "could not be carried out"})
    return {"decided": len(done), "proposal_ids": done, "skipped": skipped}
