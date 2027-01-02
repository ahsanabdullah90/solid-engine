"""The Duplicates screen: list, ignore, resolve and compare."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.answer import Answer
from app.db.models import (
    Asset,
    AssetStatus,
    DuplicateGroup,
    DuplicateGroupStatus,
    DuplicateMember,
)
from app.db.session import get_db
from app.modules.duplicates.compare import compare_group, unpack_summary
from app.modules.duplicates.dedup import ResolveRefused, copies_to_set_aside, keep_all, pdf_of
from app.modules.duplicates.side_text import SideText, as_sentences, side_text
from app.services.asset_files import compute_unified_diff, load_verified_asset_path
from app.services.executor import SafeExecutionError, SafeExecutor

router = APIRouter(prefix="/api")

_GONE = (AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED)


class TextDiff(Answer):
    left_label: str
    right_label: str
    added_lines: int
    removed_lines: int
    lines: list[str]
    cut: bool  # there are more differences than are listed
    identical: bool  # both texts were read to the end and are the same
    left: SideText
    right: SideText


class DuplicateMemberRead(BaseModel):
    asset_id: uuid.UUID
    full_path: str
    filename: str
    size_bytes: int
    canonical_score: float
    gone: bool = False  # no longer at its place: shown, but nothing to keep or set aside


class DuplicateGroupRead(BaseModel):
    id: uuid.UUID
    match_type: str
    similarity_score: float
    canonical_asset_id: uuid.UUID | None
    diff_summary: str | None
    diff_method: str | None = None  # claude | local_ai | plain, once compared
    reclaimable_bytes: int
    # "Word", "Excel" or "PowerPoint" when the group is such a file and a PDF of much the same text.
    pdf_of: str | None = None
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
    audit_ids: list[str]  # one for each file moved, to undo it with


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
    """The text of both files, and the lines that differ. All of it stays on this computer."""
    sides = []
    for asset_id in (left_id, right_id):
        asset, path = await load_verified_asset_path(db, asset_id)
        sides.append((asset, path, await side_text(asset, path)))
    (left_asset, left_path, left), (right_asset, right_path, right) = sides

    other_kind = left_path.suffix.lower() != right_path.suffix.lower()

    def differences() -> dict:
        old, new = left.text, right.text
        if other_kind:
            old, new = as_sentences(old), as_sentences(new)
        return compute_unified_diff(
            old, new, left_label=left_asset.filename, right_label=right_asset.filename
        )

    diff = await asyncio.to_thread(differences)  # long texts: other requests go on meanwhile
    identical = not diff["lines"] and left.complete and right.complete and bool(left.text.strip())
    return {**diff, "identical": identical, "left": left, "right": right}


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
    # Only what the list shows: a whole record carries 1,024 numbers for search, and 6,000 of
    # them took seconds. Joined, not listed by id: one query takes at most 32,767 values.
    members = (
        select(DuplicateMember.asset_id)
        .join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id)
        .where(DuplicateGroup.status == DuplicateGroupStatus.OPEN)
    )
    assets_by_id = {
        row.id: row
        for row in await db.execute(
            select(Asset.id, Asset.full_path, Asset.filename, Asset.size_bytes, Asset.status).where(
                Asset.id.in_(members)
            )
        )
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
                        gone=asset.status in _GONE,
                    )
                )
        here = [row for row in member_rows if not row.gone]
        if len(here) < 2:
            continue  # nothing left to choose between
        keep = grp.canonical_asset_id
        if keep and keep not in {row.asset_id for row in here}:
            keep = max(here, key=lambda row: row.canonical_score).asset_id
        office = pdf_of(grp.match_type, [row.filename for row in here])
        # A document and its PDF are both wanted: neither is counted as space to win back.
        reclaimable = 0 if office else sum(row.size_bytes for row in here if row.asset_id != keep)
        diff_text, diff_meta = unpack_summary(grp.diff_summary)
        output.append(
            DuplicateGroupRead(
                id=grp.id,
                match_type=grp.match_type.value,
                similarity_score=grp.similarity_score,
                canonical_asset_id=keep,
                diff_summary=diff_text,
                diff_method=(diff_meta or {}).get("method"),
                reclaimable_bytes=reclaimable,
                pdf_of=office,
                members=member_rows,
            )
        )
    return output


@router.post("/duplicates/{group_id}/ignore", response_model=IgnoredGroup, tags=["operations"])
async def ignore_duplicate_group(
    group_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Keep all its files. The group does not come back unless one of them changes."""
    group = await db.scalar(
        select(DuplicateGroup)
        .where(DuplicateGroup.id == group_id)
        .options(selectinload(DuplicateGroup.members))
    )
    if not group:
        raise HTTPException(status_code=404, detail="Duplicate group not found.")
    await keep_all(db, group)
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
        audit_ids: list[str] = []
        for asset in copies:
            try:
                log = await SafeExecutor.quarantine_asset(
                    db, asset, reason=f"Resolved duplicate group {group.id}; kept {keep_id}"
                )
                audit_ids.append(str(log.id))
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
        "audit_ids": audit_ids,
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
