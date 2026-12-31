from __future__ import annotations

import asyncio
import os
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.change_time import record_without_a_change
from app.db.models import (
    Asset,
    AssetLink,
    AssetStatus,
    DuplicateGroup,
    DuplicateGroupStatus,
    DuplicateMatchType,
    DuplicateMember,
    Project,
)
from app.modules.duplicates.compare import pack_summary, unpack_summary
from app.services.event_bus import publish_event
from app.services.hashing import compute_fast_hash, compute_sha256, in_a_bin, openable_path

NOISY_NAME_PATTERN = re.compile(
    r"(copy|duplicate|\(\d+\)|_v\d+|final|temp|backup|downloads)", re.IGNORECASE
)
_LIST_LEVEL = "list"  # WorkLevel.LIST value (asserted in tests); avoids importing workload here
ACTIVE_DEDUP_STATUSES = {
    AssetStatus.NEW,
    AssetStatus.INDEXED,
    AssetStatus.LINKED,
    AssetStatus.INBOX,
}


def score_canonical_asset(
    asset: Asset,
    *,
    in_project_folder: bool = False,
    has_verified_link: bool = False,
) -> float:
    """Score how likely an asset is to be the canonical copy to keep."""
    score = 50.0
    if in_project_folder:
        score += 30.0
    if has_verified_link:
        score += 20.0

    # Prefer cleaner filenames and non-Downloads locations
    if NOISY_NAME_PATTERN.search(asset.filename):
        score -= 12.0
    if "downloads" in asset.full_path.lower():
        score -= 10.0

    # Slightly favor shorter paths and earlier original creation dates
    depth = len(asset.full_path.replace("\\", "/").split("/"))
    score -= min(depth * 0.5, 8.0)
    if asset.file_created_at:
        age_days = max(0.0, (datetime.now(UTC) - asset.file_created_at).days)
        score += min(age_days * 0.01, 5.0)
    return round(score, 2)


async def _ensure_sha256(db: AsyncSession, asset: Asset) -> str | None:
    if asset.sha256:
        return asset.sha256
    digest = await asyncio.to_thread(compute_sha256, asset.full_path)
    if digest:
        await record_without_a_change(db, asset, sha256=digest)
    return digest


async def _score_context(
    db: AsyncSession,
    asset: Asset,
    *,
    project_folders: list[str] | None = None,
    verified_asset_ids: set[uuid.UUID] | None = None,
) -> tuple[bool, bool]:
    folders = (
        project_folders
        if project_folders is not None
        else [
            folder
            for folder in (
                await db.scalars(
                    select(Project.canonical_folder).where(Project.canonical_folder.is_not(None))
                )
            ).all()
            if folder
        ]
    )
    in_project_folder = any(asset.full_path.startswith(folder) for folder in folders)
    if verified_asset_ids is not None:
        return in_project_folder, asset.id in verified_asset_ids

    verified = await db.scalar(
        select(AssetLink.id).where(
            AssetLink.asset_id == asset.id,
            AssetLink.verified_by_user.is_(True),
        )
    )
    return in_project_folder, verified is not None


_OFFICE = {
    **dict.fromkeys((".doc", ".docx", ".docm"), "Word"),
    **dict.fromkeys((".xls", ".xlsx", ".xlsm"), "Excel"),
    **dict.fromkeys((".ppt", ".pptx", ".pptm"), "PowerPoint"),
}


def pdf_of(match_type: DuplicateMatchType, filenames: list[str]) -> str | None:
    """ "Word", "Excel" or "PowerPoint" for one such file and one PDF with nearly the same text.
    It does not say that the PDF was made from the file."""
    if match_type != DuplicateMatchType.NEAR_TEXT or len(filenames) != 2:
        return None
    first, second = (os.path.splitext(name)[1].lower() for name in filenames)
    if first == ".pdf":
        first, second = second, first
    return _OFFICE.get(first) if second == ".pdf" else None


def _state(asset: Asset) -> list:
    changed = asset.file_modified_at
    return [asset.sha256, asset.size_bytes, changed.isoformat() if changed else None]


async def keep_all(db: AsyncSession, group: DuplicateGroup) -> None:
    """Note what the group's files were when they were all kept. `group.members` must be loaded."""
    ids = [member.asset_id for member in group.members]
    assets = (await db.scalars(select(Asset).where(Asset.id.in_(ids)))).all()
    text, meta = unpack_summary(group.diff_summary)
    kept = {str(asset.id): _state(asset) for asset in assets}
    group.diff_summary = pack_summary(text or "", {**(meta or {}), "kept": kept})


def _unchanged(asset: Asset, group: DuplicateGroup) -> bool:
    _, meta = unpack_summary(group.diff_summary)
    then = (meta or {}).get("kept", {}).get(str(asset.id))
    if then is None:  # kept before its files were noted: unchanged since that day
        changed, kept_at = asset.file_modified_at, group.resolved_at
        return kept_at is not None and (changed is None or changed <= kept_at)
    sha256, size, changed = _state(asset)
    return [size, changed] == then[1:] and (not sha256 or not then[0] or sha256 == then[0])


async def kept_groups(db: AsyncSession, asset_id: uuid.UUID) -> list[DuplicateGroup]:
    """The groups holding this file whose files the person said to keep, all asked for at once."""
    groups = await db.scalars(
        select(DuplicateGroup)
        .join(DuplicateMember)
        .where(
            DuplicateGroup.status == DuplicateGroupStatus.IGNORED,
            DuplicateMember.asset_id == asset_id,
        )
        .options(selectinload(DuplicateGroup.members))
    )
    return list(groups.all())


def kept_together(groups: list[DuplicateGroup], assets: list[Asset]) -> bool:
    """True when all of these were kept in one group, and none of them changed since."""
    ids = {asset.id for asset in assets}
    return any(
        ids <= {member.asset_id for member in group.members}
        and all(_unchanged(asset, group) for asset in assets)
        for group in groups
    )


async def detect_exact_duplicates(db: AsyncSession, asset: Asset) -> DuplicateGroup | None:
    """3-stage exact deduplication: size_bytes -> fast_hash -> full sha256."""
    if (
        asset.status not in ACTIVE_DEDUP_STATUSES
        or asset.size_bytes <= 0
        or getattr(asset, "work_level", None) == _LIST_LEVEL
    ):
        return None  # "list only" files are never opened, so never hashed

    # Stage 1: size_bytes pre-filter (list-only files are not candidates: they would need hashing)
    same_size = list(
        (
            await db.scalars(
                select(Asset).where(
                    Asset.id != asset.id,
                    Asset.size_bytes == asset.size_bytes,
                    Asset.status.in_(ACTIVE_DEDUP_STATUSES),
                    or_(Asset.work_level.is_(None), Asset.work_level != _LIST_LEVEL),
                )
            )
        ).all()
    )
    if not same_size:
        return None

    # Stage 2: fast_hash (64KB head + tail)
    if not asset.fast_hash:
        digest = await asyncio.to_thread(compute_fast_hash, asset.full_path)
        if digest:
            await record_without_a_change(db, asset, fast_hash=digest)
    if not asset.fast_hash:
        return None

    fast_matches: list[Asset] = []
    for candidate in same_size:
        if not candidate.fast_hash:
            digest = await asyncio.to_thread(compute_fast_hash, candidate.full_path)
            if digest:
                await record_without_a_change(db, candidate, fast_hash=digest)
        if candidate.fast_hash == asset.fast_hash:
            fast_matches.append(candidate)
    if not fast_matches:
        return None

    # Stage 3: full SHA-256 verification
    target_sha = await _ensure_sha256(db, asset)
    if not target_sha:
        return None

    exact_matches: list[Asset] = [asset]
    for candidate in fast_matches:
        cand_sha = await _ensure_sha256(db, candidate)
        if cand_sha == target_sha:
            exact_matches.append(candidate)

    if len(exact_matches) < 2 or kept_together(await kept_groups(db, asset.id), exact_matches):
        return None

    # Reuse an existing open EXACT group if any member is already tracked
    member_ids = [a.id for a in exact_matches]
    existing_group = await db.scalar(
        select(DuplicateGroup)
        .join(DuplicateMember)
        .where(
            DuplicateGroup.match_type == DuplicateMatchType.EXACT,
            DuplicateGroup.status == DuplicateGroupStatus.OPEN,
            DuplicateMember.asset_id.in_(member_ids),
        )
        .options(selectinload(DuplicateGroup.members))
    )

    if existing_group is None:
        existing_group = DuplicateGroup(
            match_type=DuplicateMatchType.EXACT,
            similarity_score=1.0,
            status=DuplicateGroupStatus.OPEN,
        )
        db.add(existing_group)
        await db.flush()
        existing_member_ids: set[uuid.UUID] = set()
    else:
        existing_member_ids = {m.asset_id for m in existing_group.members}

    # Preload scoring context once per exact-duplicate cluster instead of N+1 queries per member
    preloaded_folders = [
        folder
        for folder in (
            await db.scalars(
                select(Project.canonical_folder).where(Project.canonical_folder.is_not(None))
            )
        ).all()
        if folder
    ]
    preloaded_verified = set(
        (
            await db.scalars(
                select(AssetLink.asset_id).where(
                    AssetLink.asset_id.in_(member_ids),
                    AssetLink.verified_by_user.is_(True),
                )
            )
        ).all()
    )

    best_asset_id: uuid.UUID | None = None
    best_score = -1e9

    for item in exact_matches:
        in_proj, verified = await _score_context(
            db,
            item,
            project_folders=preloaded_folders,
            verified_asset_ids=preloaded_verified,
        )
        score = score_canonical_asset(item, in_project_folder=in_proj, has_verified_link=verified)
        if score > best_score:
            best_score = score
            best_asset_id = item.id

        if item.id not in existing_member_ids:
            db.add(
                DuplicateMember(
                    group_id=existing_group.id,
                    asset_id=item.id,
                    canonical_score=score,
                )
            )

    existing_group.canonical_asset_id = best_asset_id
    await db.commit()
    await db.refresh(existing_group)
    await publish_event(
        "DUPLICATE_FOUND",
        "Exact duplicate detected",
        asset.filename,
        severity="warning",
        payload={"group_id": str(existing_group.id), "asset_id": str(asset.id)},
    )
    return existing_group


class ResolveRefused(Exception):
    """Why a duplicate group cannot be resolved as asked. Nothing has been moved."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _is_file(path: str) -> bool:
    return openable_path(path).is_file()


def _same_file(first: str, second: str) -> bool:
    return os.path.samefile(openable_path(first), openable_path(second))


async def copies_to_set_aside(
    db: AsyncSession,
    group: DuplicateGroup,
    keep_id: uuid.UUID,
    shown_ids: list[uuid.UUID] | None = None,
) -> list[Asset]:
    """The copies that may be quarantined so that `keep_id` stays. The last good copy never is.

    Every check is made before the first file moves. `group.members` must be loaded.
    `shown_ids` are the files the owner was looking at: an open group can gain more.
    """
    if group.status != DuplicateGroupStatus.OPEN:
        raise ResolveRefused(409, "This group is already closed, so nothing was moved.")
    if shown_ids is not None and any(m.asset_id not in set(shown_ids) for m in group.members):
        raise ResolveRefused(
            409, "Another copy joined this group. Look at it first. Nothing was moved."
        )
    if keep_id not in {m.asset_id for m in group.members}:
        raise ResolveRefused(
            400, "The file to keep is not a copy in this group. Nothing was moved."
        )

    keep = await db.get(Asset, keep_id)
    gone = (AssetStatus.MISSING, AssetStatus.QUARANTINED)
    if keep is None or keep.status in gone or not await asyncio.to_thread(_is_file, keep.full_path):
        name = f"'{keep.filename}'" if keep else "The file to keep"
        raise ResolveRefused(409, f"{name} is no longer there, so nothing was moved.")

    if in_a_bin(keep.full_path):
        raise ResolveRefused(409, f"'{keep.filename}' is in the Recycle Bin, so nothing was moved.")

    exact = group.match_type == DuplicateMatchType.EXACT
    keep_hash = await asyncio.to_thread(compute_sha256, keep.full_path) if exact else None
    if exact and not keep_hash:
        raise ResolveRefused(409, f"'{keep.filename}' could not be read, so nothing was moved.")

    copies: list[Asset] = []
    for member in group.members:
        asset = await db.get(Asset, member.asset_id)
        if asset is None or asset.id == keep_id or asset.status == AssetStatus.QUARANTINED:
            continue
        if not await asyncio.to_thread(_is_file, asset.full_path):
            if asset.status in (AssetStatus.MISSING, AssetStatus.ARCHIVED):
                continue  # already known to be gone: there is nothing to set aside
            raise ResolveRefused(
                409, f"'{asset.filename}' is no longer there, so nothing was moved."
            )
        if await asyncio.to_thread(_same_file, keep.full_path, asset.full_path):
            raise ResolveRefused(
                409,
                f"'{asset.filename}' and '{keep.filename}' are one file on disk, "
                "so nothing was moved.",
            )
        if exact and await asyncio.to_thread(compute_sha256, asset.full_path) != keep_hash:
            raise ResolveRefused(
                409,
                f"'{asset.filename}' is no longer the same as '{keep.filename}', "
                "so nothing was moved.",
            )
        copies.append(asset)
    return copies
