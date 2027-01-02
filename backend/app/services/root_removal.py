"""Stop watching a folder: forget what the app indexed there, keep the files and the history.

Only database records are touched. Nothing on disk changes.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Text, cast, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ActionProposal,
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    AuditLog,
    DuplicateGroup,
    DuplicateGroupStatus,
    DuplicateMember,
    WatchedRoot,
)
from app.db.models_expiry import TrackedExpiry
from app.services.privacy import folder_forms, lies_in, note_held_copies, under_folders


class StillKeepsFiles(Exception):
    """A private folder that cannot be removed: files would stop being private with it."""

    def __init__(self, count: int, *, nested: bool) -> None:
        one = count == 1
        if nested:
            files = "its 1 file" if one else f"its {count} files"
            super().__init__(
                "This folder lies inside a folder that is not private. Removing it would end "
                f"the privacy of {files}. Pause it instead, or make the outer folder private first."
            )
        else:
            files = "1 file that came" if one else f"{count} files that came"
            super().__init__(
                f"{files} from this private folder {'is' if one else 'are'} now somewhere else. "
                "Removing it would end their privacy. Pause it instead, or move them back first."
            )


def _deepest_holder(path: str, others: list[WatchedRoot]) -> WatchedRoot | None:
    holders = (r for r in others if Path(path).is_relative_to(r.root_path))
    return max(holders, key=lambda r: len(Path(r.root_path).parts), default=None)


async def _refuse_ending_privacy(db: AsyncSession, root: WatchedRoot) -> None:
    """A record says where its file is private from by the folder it belongs to, wherever the
    file is now. So a private folder stays while a file outside it would lose that."""
    if not root.local_only:
        return
    others = list((await db.scalars(select(WatchedRoot).where(WatchedRoot.id != root.id))).all())
    paths = list(
        await db.scalars(
            select(Asset.full_path).where(
                Asset.root_id == root.id, Asset.status != AssetStatus.ARCHIVED
            )
        )
    )
    # Files inside it that an open folder's record holds are private only as long as it is.
    open_ids = [r.id for r in others if not r.local_only]
    inside = list(
        await db.scalars(
            select(Asset.full_path).where(
                Asset.root_id.in_(open_ids),
                Asset.status != AssetStatus.ARCHIVED,
                or_(*under_folders(Asset.full_path, [root.root_path])),
            )
        )
    )

    def count() -> int:
        still_private = folder_forms(r.root_path for r in others if r.local_only)
        this = folder_forms([root.root_path])
        lost = 0
        for path in paths:
            if lies_in(path, still_private):
                continue  # another private folder holds it
            if _deepest_holder(path, others) is None:  # inside the folder it is only dropped
                lost += not Path(path).is_relative_to(root.root_path)
            else:
                lost += 1
        for path in inside:
            lost += lies_in(path, this) and not lies_in(path, still_private)
        return lost

    lost = await asyncio.to_thread(count)  # many files: the app must not stand still
    if lost:
        outer = _deepest_holder(root.root_path, others)
        raise StillKeepsFiles(lost, nested=outer is not None and not outer.local_only)


async def _hand_over_files_still_watched(db: AsyncSession, root: WatchedRoot) -> None:
    """Files that sit inside another watched folder (nested, or moved there) stay indexed."""
    others = (await db.scalars(select(WatchedRoot).where(WatchedRoot.id != root.id))).all()
    if not others:
        return
    rows = await db.execute(select(Asset.id, Asset.full_path).where(Asset.root_id == root.id))
    for asset_id, full_path in rows.all():
        new_home = _deepest_holder(full_path, list(others))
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
    await _refuse_ending_privacy(db, root)
    await _hand_over_files_still_watched(db, root)
    if root.local_only:  # its records go: what is a copy of one of them is noted first
        theirs = list(await db.scalars(select(Asset).where(Asset.root_id == root.id)))
        for start in range(0, len(theirs), 500):
            await note_held_copies(db, theirs[start : start + 500])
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
