from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.answer import Answer
from app.db import suggestions
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    DuplicateGroup,
    DuplicateGroupStatus,
    LinkSource,
    LinkTargetType,
    Project,
    ProposalStatus,
    WatchedRoot,
)
from app.db.session import get_db
from app.modules.rules.feedback_learning import (
    recompute_project_centroid,
    record_user_feedback,
)
from app.services import intake_release, job_queue, pc_faults
from app.services.executor import ChangedSinceMove, MovedOutside, SafeExecutionError, SafeExecutor
from app.services.module_state import CLOUD_SEND_MARK, clear_skipped, is_on_after_saving
from app.services.privacy import private_category_ids
from app.services.read_result import read_note
from app.services.runtime_settings import get_runtime_value
from app.watcher.reconciler import reconcile_root

router = APIRouter(prefix="/api", tags=["operations"])


class DashboardSummary(BaseModel):
    total_assets: int
    linked_count: int
    inbox_count: int
    missing_count: int
    quarantined_count: int
    open_duplicate_groups: int
    reclaimable_bytes: int
    pending_proposals: int
    total_projects: int
    total_roots: int


class AssetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    root_id: uuid.UUID
    full_path: str
    filename: str
    ext: str
    size_bytes: int
    sha256: str | None
    summary: str | None
    tags: list[str]
    status: AssetStatus
    work_level: str | None = None
    text_source: str | None = None
    missing_since: datetime | None
    last_seen_at: datetime


class AssetLinkRead(BaseModel):
    target_type: LinkTargetType
    target_id: uuid.UUID
    name: str
    # The file counts as private because of this link.
    private: bool


class AssetRow(AssetRead):
    links: list[AssetLinkRead]
    # Why the last reading left something out, in words for the person (services/read_result.py).
    read_note: str | None = None
    # Only for a file filed out of an intake folder into an open one (services/intake_release.py).
    cloud_release: Literal["allow", "private_again", "kept"] | None = None
    cloud_release_folder: str | None = None


class UnlinkResult(Answer):
    asset_id: str
    status: AssetStatus


class ManualLinkRequest(BaseModel):
    target_type: LinkTargetType
    target_id: uuid.UUID


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    action_type: str
    source_path: str | None
    dest_path: str | None
    sha256_before: str | None
    sha256_after: str | None
    details: dict = Field(default_factory=dict)
    reversible: bool
    reverted_at: datetime | None
    created_at: datetime


@router.get("/dashboard/summary", response_model=DashboardSummary)
async def get_dashboard_summary(db: AsyncSession = Depends(get_db)) -> DashboardSummary:
    status_rows = (
        await db.execute(select(Asset.status, func.count(Asset.id)).group_by(Asset.status))
    ).all()
    status_counts = {status_val: int(cnt) for status_val, cnt in status_rows}
    total_assets = sum(status_counts.values())
    linked_count = status_counts.get(AssetStatus.LINKED, 0)
    inbox_count = status_counts.get(AssetStatus.INBOX, 0)
    missing_count = status_counts.get(AssetStatus.MISSING, 0)
    quarantined_count = status_counts.get(AssetStatus.QUARANTINED, 0)

    pending_proposals = int(
        await db.scalar(
            select(func.count(ActionProposal.id)).where(
                ActionProposal.status == ProposalStatus.PROPOSED
            )
        )
        or 0
    )
    total_projects = int(await db.scalar(select(func.count(Project.id))) or 0)
    total_roots = int(await db.scalar(select(func.count(WatchedRoot.id))) or 0)

    open_groups = list(
        (
            await db.scalars(
                select(DuplicateGroup)
                .where(DuplicateGroup.status == DuplicateGroupStatus.OPEN)
                .options(selectinload(DuplicateGroup.members))
            )
        ).all()
    )
    non_canonical_ids = {
        member.asset_id
        for grp in open_groups
        for member in grp.members
        if member.asset_id != grp.canonical_asset_id
    }
    sizes_by_id: dict[uuid.UUID, int] = {}
    if non_canonical_ids:
        size_rows = (
            await db.execute(
                select(Asset.id, Asset.size_bytes).where(Asset.id.in_(non_canonical_ids))
            )
        ).all()
        sizes_by_id = {aid: int(sz or 0) for aid, sz in size_rows}

    reclaimable = sum(
        sizes_by_id.get(member.asset_id, 0)
        for grp in open_groups
        for member in grp.members
        if member.asset_id != grp.canonical_asset_id
    )

    return DashboardSummary(
        total_assets=total_assets,
        linked_count=linked_count,
        inbox_count=inbox_count,
        missing_count=missing_count,
        quarantined_count=quarantined_count,
        open_duplicate_groups=len(open_groups),
        reclaimable_bytes=reclaimable,
        pending_proposals=pending_proposals,
        total_projects=total_projects,
        total_roots=total_roots,
    )


class RootScanStats(Answer):
    scanned: int
    missing: int
    skipped_repos: int
    blocked: int | None = None  # only when the folder was not recognised


class RootScan(Answer):
    root_id: str
    # A scan in the background says it is queued; one that ran says what it found.
    status: str | None = None
    enqueued: bool | None = None
    job_id: str | None = None
    stats: RootScanStats | None = None


DATABASE_SILENT = "The database did not answer. Try again in a minute."


async def _scan_now(db: AsyncSession, root: WatchedRoot) -> dict[str, int]:
    try:
        stats = await reconcile_root(db, root)
    except Exception as exc:
        if pc_faults.cause(exc) != pc_faults.WAIT:
            raise
        raise HTTPException(status_code=503, detail=DATABASE_SILENT) from exc
    if stats.pop("already_running", 0):
        raise HTTPException(status_code=409, detail="A scan of this folder is already running.")
    return stats


@router.post(
    "/roots/{root_id}/reconcile",
    response_model=RootScan,
    response_model_exclude_unset=True,
)
async def trigger_reconcile(
    root_id: uuid.UUID,
    background: bool = Query(
        default=False,
        description="Enqueue reconciliation via ARQ instead of awaiting inline",
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        root = await db.get(WatchedRoot, root_id)
    except Exception as exc:
        if pc_faults.cause(exc) != pc_faults.WAIT:
            raise
        raise HTTPException(status_code=503, detail=DATABASE_SILENT) from exc
    if not root:
        raise HTTPException(status_code=404, detail="Watched root not found.")
    if background:
        try:
            job_id = await job_queue.enqueue("reconcile_root_job", str(root_id))
            return {
                "root_id": str(root_id),
                "status": "queued",
                "enqueued": True,
                "job_id": job_id,
            }
        except Exception:
            stats = await _scan_now(db, root)
            return {
                "root_id": str(root_id),
                "status": "completed",
                "enqueued": False,
                "stats": stats,
            }

    return {"root_id": str(root_id), "stats": await _scan_now(db, root)}


@router.get("/assets", response_model=list[AssetRow])
async def list_assets(
    status: AssetStatus | None = Query(default=None),
    root_id: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, description="Substring match on filename"),
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[AssetRow]:
    stmt = select(Asset).order_by(Asset.updated_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Asset.status == status)
    if root_id:
        stmt = stmt.where(Asset.root_id == root_id)
    if q:
        stmt = stmt.where(Asset.filename.ilike(f"%{q}%"))
    assets = (await db.scalars(stmt)).all()
    links = await _links_of(db, [asset.id for asset in assets])
    notes = await asyncio.to_thread(lambda: [read_note(asset) for asset in assets])
    offers = await intake_release.offers(db, list(assets))
    return [
        AssetRow(
            **AssetRead.model_validate(asset).model_dump(),
            links=links.get(asset.id, []),
            read_note=note,
            cloud_release=offers.get(asset.id, (None, None))[0],
            cloud_release_folder=offers.get(asset.id, (None, None))[1],
        )
        for asset, note in zip(assets, notes, strict=True)
    ]


async def _release_step(step: Awaitable[None]) -> None:
    try:
        await step
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="File not found.") from exc
    except intake_release.Refused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/assets/{asset_id}/allow-cloud", status_code=204)
async def allow_cloud_for_file(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    """One file filed out of an intake folder stops being private. The owner's own click."""
    await _release_step(intake_release.release(db, asset_id))


@router.post("/assets/{asset_id}/keep-private", status_code=204)
async def keep_file_private_again(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    await _release_step(intake_release.keep_private_again(db, asset_id))


async def _links_of(
    db: AsyncSession, asset_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[AssetLinkRead]]:
    """What each file is filed under, by name."""
    stmt = select(AssetLink).where(AssetLink.asset_id.in_(asset_ids)).order_by(AssetLink.created_at)
    links = (await db.scalars(stmt)).all()
    if not links:
        return {}
    projects = {p.id: p.name for p in (await db.scalars(select(Project))).all()}
    categories = {c.id: c for c in (await db.scalars(select(Category))).all()}
    guarded = await get_runtime_value(db, "private_categories_stay_local")
    private_ids = await private_category_ids(db) if guarded else set()
    found: dict[uuid.UUID, list[AssetLinkRead]] = {}
    for link in links:
        private = False
        if link.target_type == LinkTargetType.PROJECT:
            name = projects.get(link.target_id)
        else:
            category = categories.get(link.target_id)
            name = category.name if category else None
            private = link.target_id in private_ids
        if name is not None:
            found.setdefault(link.asset_id, []).append(
                AssetLinkRead(
                    target_type=link.target_type,
                    target_id=link.target_id,
                    name=name,
                    private=private,
                )
            )
    return found


class LinkFeedback(Answer):
    centroid_updated: bool
    learned_rule_id: str | None
    learned_rule_name: str | None


class LinkResult(Answer):
    asset_id: str
    status: AssetStatus
    feedback: LinkFeedback


@router.post("/assets/{asset_id}/link", response_model=LinkResult)
async def link_asset_manually(
    asset_id: uuid.UUID,
    payload: ManualLinkRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """1-click user triage from the Inbox to a Project or Personal Category."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")

    target_model = Project if payload.target_type == LinkTargetType.PROJECT else Category
    target = await db.get(target_model, payload.target_id)
    if not target:
        raise HTTPException(
            status_code=404, detail=f"{payload.target_type.value.title()} target not found."
        )

    existing = await db.scalar(
        select(AssetLink).where(
            AssetLink.asset_id == asset.id,
            AssetLink.target_type == payload.target_type,
            AssetLink.target_id == payload.target_id,
        )
    )
    if existing:
        existing.verified_by_user = True
        existing.confidence = 1.0
    else:
        db.add(
            AssetLink(
                asset_id=asset.id,
                target_type=payload.target_type,
                target_id=payload.target_id,
                confidence=1.0,
                rationale="Linked manually by user",
                source=LinkSource.USER,
                verified_by_user=True,
            )
        )
    asset.status = AssetStatus.LINKED
    await suggestions.filed_by_hand(db, asset.id, payload.target_type, payload.target_id)
    clear_skipped(asset, CLOUD_SEND_MARK)  # the owner filed it: an owed cloud send is moot
    await db.commit()
    feedback = {"centroid_updated": False, "learned_rule_id": None, "learned_rule_name": None}
    if await is_on_after_saving(db, "rules"):
        feedback = await record_user_feedback(
            db, asset=asset, target_type=payload.target_type, target_id=payload.target_id
        )
    return {"asset_id": str(asset.id), "status": asset.status.value, "feedback": feedback}


@router.delete("/assets/{asset_id}/link/{target_type}/{target_id}", response_model=UnlinkResult)
async def remove_link(
    asset_id: uuid.UUID,
    target_type: LinkTargetType,
    target_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Take back a wrong link. The file itself is not touched."""
    asset = await db.get(Asset, asset_id)
    link = await db.scalar(
        select(AssetLink).where(
            AssetLink.asset_id == asset_id,
            AssetLink.target_type == target_type,
            AssetLink.target_id == target_id,
        )
    )
    if not asset or not link:
        raise HTTPException(status_code=404, detail="That file is not linked there.")

    # The record of the correction: what was removed, and who had made it.
    db.add(
        AuditLog(
            action_type="LINK_REMOVED",
            source_path=asset.full_path,
            details={
                "asset_id": str(asset.id),
                "target_type": target_type.value,
                "target_id": str(target_id),
                "made_by": link.source.value,
                "confidence": link.confidence,
                "verified_by_user": link.verified_by_user,
            },
            reversible=False,
        )
    )
    await db.delete(link)
    await db.flush()
    others = select(AssetLink.id).where(AssetLink.asset_id == asset.id).limit(1)
    if not await db.scalar(others):
        if asset.status == AssetStatus.LINKED:
            asset.status = AssetStatus.INBOX
        if asset.status_before_missing == AssetStatus.LINKED:  # for when it is found again
            asset.status_before_missing = AssetStatus.INBOX
    # A move still waiting for approval would take the file into what was just removed.
    # One statement, so an answer given at the same moment is never written over.
    await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.asset_id == asset.id,
            ActionProposal.status == ProposalStatus.PROPOSED,
            ActionProposal.payload["target_id"].astext == str(target_id),
        )
        .values(status=ProposalStatus.REJECTED, decided_at=datetime.now(UTC))
    )
    await suggestions.decide(db, asset.id, target_type, target_id, suggestions.UNLINKED)
    await db.commit()
    if target_type == LinkTargetType.PROJECT and await is_on_after_saving(db, "rules"):
        await recompute_project_centroid(db, target_id)
    return {"asset_id": str(asset.id), "status": asset.status.value}


@router.get("/audit", response_model=list[AuditLogRead])
async def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=100_000),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
    return list((await db.scalars(stmt)).all())


class RollbackRequest(BaseModel):
    # Hashes of changed files the owner agrees to move back, as each refusal named them.
    accept_sha256: list[str] = Field(default_factory=list, max_length=4)
    # For a file moved again outside the app: the place it goes back from, as the refusal named it.
    accept_path: str | None = None


class UndoRefusal(BaseModel):
    """What the person can still agree to: a changed file, or one moved again elsewhere."""

    detail: str
    current_sha256: str | None = None
    current_path: str | None = None


@router.post(
    "/audit/{audit_id}/rollback",
    response_model=AuditLogRead,
    responses={409: {"model": UndoRefusal, "description": "The file changed or moved since"}},
)
async def rollback_action(
    audit_id: uuid.UUID,
    payload: RollbackRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> AuditLog | JSONResponse:
    accept = payload.accept_sha256 if payload else []
    try:
        return await SafeExecutor.rollback_audit_log(
            db, audit_id, accept_sha256=accept, accept_path=payload.accept_path if payload else None
        )
    except ChangedSinceMove as exc:
        refusal = UndoRefusal(detail=str(exc), current_sha256=exc.current_sha256)
        return JSONResponse(status_code=409, content=refusal.model_dump(exclude_none=True))
    except MovedOutside as exc:
        refusal = UndoRefusal(detail=str(exc), current_path=exc.current_path)
        return JSONResponse(status_code=409, content=refusal.model_dump(exclude_none=True))
    except SafeExecutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
