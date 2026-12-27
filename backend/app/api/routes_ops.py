from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.schemas import CliAuditReport, CliTools, IgnoredGroup, ResolvedGroup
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
from app.services import job_queue
from app.services.cli_audits import AuditMode, detect_cli_audit_tools, run_czkawka_audit
from app.services.dedup import ResolveRefused, copies_to_set_aside
from app.services.duplicate_compare import unpack_summary
from app.services.executor import SafeExecutionError, SafeExecutor
from app.services.feedback_learning import record_user_feedback
from app.services.module_state import CLOUD_SEND_MARK, clear_skipped, is_on_after_saving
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


class ManualLinkRequest(BaseModel):
    target_type: LinkTargetType
    target_id: uuid.UUID


class DuplicateMemberRead(BaseModel):
    asset_id: uuid.UUID
    full_path: str
    filename: str
    size_bytes: int
    canonical_score: float


class DuplicateGroupRead(BaseModel):
    id: uuid.UUID
    match_type: str
    similarity_score: float
    canonical_asset_id: uuid.UUID | None
    diff_summary: str | None
    diff_method: str | None = None  # claude | local_ai | plain, once compared
    reclaimable_bytes: int
    members: list[DuplicateMemberRead]


class ResolveDuplicateRequest(BaseModel):
    canonical_asset_id: uuid.UUID | None = None
    # The group's files as the screen showed them; with a file it did not show, nothing moves.
    shown_asset_ids: list[uuid.UUID] | None = None


class CliAuditRequest(BaseModel):
    mode: AuditMode = "broken_files"
    root_id: uuid.UUID | None = None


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


@router.post("/roots/{root_id}/reconcile")
async def trigger_reconcile(
    root_id: uuid.UUID,
    background: bool = Query(
        default=False,
        description="Enqueue reconciliation via ARQ instead of awaiting inline",
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    root = await db.get(WatchedRoot, root_id)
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
            stats = await reconcile_root(db, root)
            return {
                "root_id": str(root_id),
                "status": "completed",
                "enqueued": False,
                "stats": stats,
            }

    stats = await reconcile_root(db, root)
    return {"root_id": str(root_id), "stats": stats}


@router.get("/assets", response_model=list[AssetRead])
async def list_assets(
    status: AssetStatus | None = Query(default=None),
    root_id: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, description="Substring match on filename"),
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[Asset]:
    stmt = select(Asset).order_by(Asset.updated_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Asset.status == status)
    if root_id:
        stmt = stmt.where(Asset.root_id == root_id)
    if q:
        stmt = stmt.where(Asset.filename.ilike(f"%{q}%"))
    return list((await db.scalars(stmt)).all())


@router.post("/assets/{asset_id}/link")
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
    clear_skipped(asset, CLOUD_SEND_MARK)  # the owner filed it: an owed cloud send is moot
    await db.commit()
    feedback = {"centroid_updated": False, "learned_rule_id": None, "learned_rule_name": None}
    if await is_on_after_saving(db, "rules"):
        feedback = await record_user_feedback(
            db, asset=asset, target_type=payload.target_type, target_id=payload.target_id
        )
    return {"asset_id": str(asset.id), "status": asset.status.value, "feedback": feedback}


@router.get("/duplicates", response_model=list[DuplicateGroupRead])
async def list_open_duplicates(db: AsyncSession = Depends(get_db)) -> list[DuplicateGroupRead]:
    groups = list(
        (
            await db.scalars(
                select(DuplicateGroup)
                .where(DuplicateGroup.status == DuplicateGroupStatus.OPEN)
                .options(selectinload(DuplicateGroup.members))
                .order_by(DuplicateGroup.created_at.desc())
            )
        ).all()
    )
    all_member_ids = {m.asset_id for grp in groups for m in grp.members}
    assets_by_id: dict[uuid.UUID, Asset] = {}
    if all_member_ids:
        assets_by_id = {
            a.id: a
            for a in (await db.scalars(select(Asset).where(Asset.id.in_(all_member_ids)))).all()
        }

    output: list[DuplicateGroupRead] = []
    for grp in groups:
        member_rows: list[DuplicateMemberRead] = []
        for m in grp.members:
            asset = assets_by_id.get(m.asset_id)
            if asset:
                member_rows.append(
                    DuplicateMemberRead(
                        asset_id=asset.id,
                        full_path=asset.full_path,
                        filename=asset.filename,
                        size_bytes=asset.size_bytes,
                        canonical_score=m.canonical_score,
                    )
                )
        reclaimable = sum(
            row.size_bytes for row in member_rows if row.asset_id != grp.canonical_asset_id
        )
        diff_text, diff_meta = unpack_summary(grp.diff_summary)
        output.append(
            DuplicateGroupRead(
                id=grp.id,
                match_type=grp.match_type.value,
                similarity_score=grp.similarity_score,
                canonical_asset_id=grp.canonical_asset_id,
                diff_summary=diff_text,
                diff_method=(diff_meta or {}).get("method"),
                reclaimable_bytes=reclaimable,
                members=member_rows,
            )
        )
    return output


@router.post("/duplicates/{group_id}/ignore", response_model=IgnoredGroup)
async def ignore_duplicate_group(
    group_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Mark an open duplicate cluster as IGNORED without moving any files."""
    group = await db.get(DuplicateGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Duplicate group not found.")
    group.status = DuplicateGroupStatus.IGNORED
    group.resolved_at = datetime.now(UTC)
    await db.commit()
    return {"group_id": str(group.id), "status": group.status.value}


# One at a time: two requests keeping different files could otherwise set aside both.
_resolve_lock = asyncio.Lock()


@router.post("/duplicates/{group_id}/resolve", response_model=ResolvedGroup)
async def resolve_duplicate_group(
    group_id: uuid.UUID,
    payload: ResolveDuplicateRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    async with _resolve_lock:
        group = await db.scalar(
            select(DuplicateGroup)
            .where(DuplicateGroup.id == group_id)
            .options(selectinload(DuplicateGroup.members))
        )
        if not group:
            raise HTTPException(status_code=404, detail="Duplicate group not found.")

        keep_id = payload.canonical_asset_id or group.canonical_asset_id
        if not keep_id:
            raise HTTPException(status_code=400, detail="No canonical_asset_id provided.")

        try:
            copies = await copies_to_set_aside(db, group, keep_id, payload.shown_asset_ids)
        except ResolveRefused as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        quarantined_ids: list[str] = []
        for asset in copies:
            try:
                await SafeExecutor.quarantine_asset(
                    db, asset, reason=f"Resolved duplicate group {group.id}; kept {keep_id}"
                )
                quarantined_ids.append(str(asset.id))
            except SafeExecutionError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        group.canonical_asset_id = keep_id
        group.status = DuplicateGroupStatus.RESOLVED
        group.resolved_at = datetime.now(UTC)
        await db.commit()
    return {
        "group_id": str(group.id),
        "kept_asset_id": str(keep_id),
        "quarantined": quarantined_ids,
    }


@router.get("/audit", response_model=list[AuditLogRead])
async def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
    return list((await db.scalars(stmt)).all())


@router.post("/audit/{audit_id}/rollback", response_model=AuditLogRead)
async def rollback_action(audit_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> AuditLog:
    try:
        return await SafeExecutor.rollback_audit_log(db, audit_id)
    except SafeExecutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/audits/cli/status", response_model=CliTools)
async def get_cli_audit_status() -> dict[str, bool]:
    """Report availability of optional CLI audit binaries such as czkawka_cli."""
    return detect_cli_audit_tools()


@router.post("/audits/cli/run", response_model=CliAuditReport, response_model_exclude_unset=True)
async def run_cli_audit_endpoint(
    payload: CliAuditRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """Run an optional read-only czkawka_cli audit across enabled WatchedRoots."""
    if payload.root_id is not None:
        root = await db.get(WatchedRoot, payload.root_id)
        if not root:
            raise HTTPException(status_code=404, detail="Watched root not found.")
        dirs = [root.root_path]
    else:
        roots = list(
            (await db.scalars(select(WatchedRoot).where(WatchedRoot.enabled.is_(True)))).all()
        )
        dirs = [r.root_path for r in roots]

    return await asyncio.to_thread(run_czkawka_audit, dirs, mode=payload.mode)
