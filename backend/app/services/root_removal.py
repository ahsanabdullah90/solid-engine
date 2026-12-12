"""Stop watching a folder: forget what the app indexed there, keep the files and the history.

Only database records are touched. Nothing on disk changes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Text, cast, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ActionProposal,
    Asset,
    AssetChunk,
    AssetLink,
    AuditLog,
    DuplicateGroup,
    DuplicateGroupStatus,
    DuplicateMember,
    WatchedRoot,
)
from app.db.models_expiry import TrackedExpiry


async def _hand_over_files_still_watched(db: AsyncSession, root: WatchedRoot) -> None:
    """Files that sit inside another watched folder (nested, or moved there) stay indexed."""
    others = (await db.scalars(select(WatchedRoot).where(WatchedRoot.id != root.id))).all()
    if not others:
        return
    deepest_first = sorted(others, key=lambda r: len(Path(r.root_path).parts), reverse=True)
    rows = await db.execute(select(Asset.id, Asset.full_path).where(Asset.root_id == root.id))
    for asset_id, full_path in rows.all():
        new_home = next(
            (r for r in deepest_first if Path(full_path).is_relative_to(r.root_path)), None
        )
        if new_home:
            await db.execute(update(Asset).where(Asset.id == asset_id).values(root_id=new_home.id))


async def _drop_from_duplicate_groups(db: AsyncSession, asset_ids) -> None:
    await db.execute(delete(DuplicateMember).where(DuplicateMember.asset_id.in_(asset_ids)))
    best_remaining = (
        select(DuplicateMember.asset_id)
        .where(DuplicateMember.group_id == DuplicateGroup.id)
        .order_by(DuplicateMember.canonical_score.desc())
        .limit(1)
        .scalar_subquery()
    )
    await db.execute(
        update(DuplicateGroup)
        .where(DuplicateGroup.canonical_asset_id.in_(asset_ids))
        .values(canonical_asset_id=best_remaining)
    )
    still_duplicated = (
        select(DuplicateMember.group_id)
        .group_by(DuplicateMember.group_id)
        .having(func.count() >= 2)
    )
    await db.execute(
        update(DuplicateGroup)
        .where(
            DuplicateGroup.status == DuplicateGroupStatus.OPEN,
            DuplicateGroup.id.not_in(still_duplicated),
        )
        .values(status=DuplicateGroupStatus.RESOLVED, resolved_at=datetime.now(UTC))
    )


async def remove_watched_root(db: AsyncSession, root: WatchedRoot) -> None:
    """Delete the folder's index records in one transaction; audit entries are all kept."""
    await _hand_over_files_still_watched(db, root)
    asset_ids = select(Asset.id).where(Asset.root_id == root.id)
    proposal_ids = select(ActionProposal.id).where(ActionProposal.asset_id.in_(asset_ids))

    await _drop_from_duplicate_groups(db, asset_ids)
    # History outlives the proposal it came from, so note the id before unlinking it.
    removed_note = func.jsonb_build_object("removed_proposal_id", cast(AuditLog.proposal_id, Text))
    await db.execute(
        update(AuditLog)
        .where(AuditLog.proposal_id.in_(proposal_ids))
        .values(details=AuditLog.details.concat(removed_note), proposal_id=None)
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        update(TrackedExpiry).where(TrackedExpiry.asset_id.in_(asset_ids)).values(asset_id=None)
    )
    for model in (ActionProposal, AssetLink, AssetChunk):
        await db.execute(
            delete(model)
            .where(model.asset_id.in_(asset_ids))
            .execution_options(synchronize_session=False)
        )
    await db.execute(
        delete(Asset).where(Asset.root_id == root.id).execution_options(synchronize_session=False)
    )
    await db.execute(delete(WatchedRoot).where(WatchedRoot.id == root.id))
    await db.commit()
