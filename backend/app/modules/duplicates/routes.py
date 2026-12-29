"""The Duplicates screen: list, ignore, resolve and compare."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.answer import Answer
from app.db.models import Asset, DuplicateGroup, DuplicateGroupStatus
from app.db.session import get_db
from app.modules.duplicates.compare import compare_group, unpack_summary
from app.modules.duplicates.dedup import ResolveRefused, copies_to_set_aside
from app.services.asset_files import (
    MAX_TEXT_PREVIEW_BYTES,
    TEXT_PREVIEW_EXTS,
    compute_unified_diff,
    load_verified_asset_path,
)
from app.services.executor import SafeExecutionError, SafeExecutor

router = APIRouter(prefix="/api")


class TextDiff(Answer):
    left_label: str
    right_label: str
    added_lines: int
    removed_lines: int
    lines: list[str]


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


class IgnoredGroup(Answer):
    group_id: str
    status: DuplicateGroupStatus


class ResolvedGroup(Answer):
    group_id: str
    kept_asset_id: str
    quarantined: list[str]


class GroupComparison(Answer):
    group_id: str
    method: Literal["saved", "claude", "local_ai", "plain"]
    private: bool
    # The summary, the suggested copy and why, as stored with the group.
    analysis: dict[str, Any]
    # Only a saved summary has it: how it was first made.
    original_method: str | None = None


@router.get("/assets/diff", response_model=TextDiff, tags=["preview-and-diff"])
async def diff_two_assets(
    left_id: uuid.UUID = Query(...),
    right_id: uuid.UUID = Query(...),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Compute a line-by-line unified diff between two text/code or extracted-document assets."""
    left_asset, left_path = await load_verified_asset_path(db, left_id)
    right_asset, right_path = await load_verified_asset_path(db, right_id)

    def _read_comparable_text(asset: Asset, fpath: Path) -> str:
        if fpath.suffix.lower() in TEXT_PREVIEW_EXTS:
            with fpath.open("rb") as f:
                return f.read(MAX_TEXT_PREVIEW_BYTES).decode("utf-8", errors="replace")
        return asset.extracted_text_preview or ""

    left_text = _read_comparable_text(left_asset, left_path)
    right_text = _read_comparable_text(right_asset, right_path)

    return compute_unified_diff(
        left_text,
        right_text,
        left_label=left_asset.filename,
        right_label=right_asset.filename,
    )


@router.get("/duplicates", response_model=list[DuplicateGroupRead], tags=["operations"])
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


@router.post("/duplicates/{group_id}/ignore", response_model=IgnoredGroup, tags=["operations"])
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


@router.post("/duplicates/{group_id}/resolve", response_model=ResolvedGroup, tags=["operations"])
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


@router.post(
    "/duplicates/{group_id}/diff",
    response_model=GroupComparison,
    response_model_exclude_unset=True,
    tags=["langgraph-and-hitl"],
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
