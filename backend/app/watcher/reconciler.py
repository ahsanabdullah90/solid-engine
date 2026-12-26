from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.services.dedup import detect_exact_duplicates
from app.services.hashing import (
    compute_fast_hash,
    compute_sha256,
    guess_mime_type,
    is_online_only,
    is_project_repo_root,
    openable_path,
    should_ignore,
)
from app.services.root_marker import check_marker, write_marker
from app.services.workload import WorkLevel, file_level, root_folder_level

logger = logging.getLogger(__name__)


def _utc_from_ts(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC)


async def upsert_single_file(
    db: AsyncSession,
    root: WatchedRoot,
    file_path: Path,
    folder_lvl: WorkLevel | None = None,
) -> Asset | None:
    """List one file, recovering external renames via SHA-256 (light work only).

    Reading, scans, image fingerprints and AI sorting happen later, in background batches.
    "List only" files are never opened: no hashes, no duplicate check.
    """
    root_path = Path(root.root_path)
    is_file = await asyncio.to_thread(openable_path(file_path).is_file)
    if not is_file or should_ignore(file_path, root_path, root.ignore_globs):
        return None
    if folder_lvl is None:
        folder_lvl = root_folder_level(root, file_path.parent)
    if folder_lvl == WorkLevel.SKIP:
        return None

    full_path = str(file_path.resolve())
    try:
        stat = await asyncio.to_thread(openable_path(file_path).stat)
    except OSError:
        return None

    level = file_level(folder_lvl, file_path, stat.st_size)
    online_only = is_online_only(stat) and not settings.read_online_only_files
    if online_only:
        level = WorkLevel.LIST  # a cloud placeholder: listed only, never opened (would download it)
    list_only = level == WorkLevel.LIST
    mtime = _utc_from_ts(stat.st_mtime)
    ctime = _utc_from_ts(stat.st_ctime)
    now = datetime.now(UTC)

    asset = await db.scalar(select(Asset).where(Asset.full_path == full_path))
    if asset:
        changed = asset.size_bytes != stat.st_size or asset.file_modified_at != mtime
        # A file that was only listed is read once its folder's level is raised.
        raised = not list_only and asset.work_level == WorkLevel.LIST.value
        if not (changed or raised or list_only) and asset.fast_hash is None:
            # It could not be read before (open in another program): try again on every scan.
            raised = await asyncio.to_thread(compute_fast_hash, file_path) is not None
        asset.work_level = level.value
        asset.last_seen_at = now
        if asset.status == AssetStatus.MISSING:
            never_read = asset.text_source is None and not list_only
            asset.status = AssetStatus.NEW if never_read else AssetStatus.INDEXED
            asset.missing_since = None
        if changed or raised:
            asset.size_bytes = stat.st_size
            asset.file_modified_at = mtime
            asset.sha256 = None
            asset.perceptual_hash = None
            if list_only:
                asset.fast_hash = None
                asset.status = AssetStatus.INDEXED
                if online_only:
                    asset.text_source = "cloud_only"
            else:
                if asset.text_source == "cloud_only":
                    asset.text_source = None  # it is on disk now: read it again
                asset.fast_hash = await asyncio.to_thread(compute_fast_hash, file_path)
                asset.status = AssetStatus.NEW
        elif list_only and asset.status == AssetStatus.NEW:
            asset.status = AssetStatus.INDEXED  # its level was lowered before it was read
        await db.commit()
        if (changed or raised) and not list_only:
            await detect_exact_duplicates(db, asset)
        return asset

    if list_only:
        asset = Asset(
            root_id=root.id,
            full_path=full_path,
            filename=file_path.name,
            ext=file_path.suffix.lower(),
            mime_type=guess_mime_type(file_path),
            size_bytes=stat.st_size,
            status=AssetStatus.INDEXED,
            work_level=level.value,
            text_source="cloud_only" if online_only else None,
            file_created_at=ctime,
            file_modified_at=mtime,
            last_seen_at=now,
        )
        db.add(asset)
        await db.commit()
        await db.refresh(asset)
        return asset

    # New path on disk: check if this is an externally moved/renamed MISSING asset
    fast_hash = await asyncio.to_thread(compute_fast_hash, file_path)
    missing_candidates = list(
        (
            await db.scalars(
                select(Asset).where(
                    Asset.root_id == root.id,
                    Asset.status == AssetStatus.MISSING,
                    Asset.size_bytes == stat.st_size,
                    Asset.fast_hash == fast_hash,
                )
            )
        ).all()
    )

    if missing_candidates:
        new_sha = await asyncio.to_thread(compute_sha256, file_path)
        for cand in missing_candidates:
            if cand.sha256 and new_sha and cand.sha256 == new_sha:
                old_path = cand.full_path
                cand.full_path = full_path
                cand.filename = file_path.name
                cand.ext = file_path.suffix.lower()
                cand.file_modified_at = mtime
                cand.last_seen_at = now
                cand.missing_since = None
                cand.status = AssetStatus.INDEXED
                cand.work_level = level.value
                db.add(
                    AuditLog(
                        action_type="EXTERNAL_MOVE_DETECTED",
                        source_path=old_path,
                        dest_path=full_path,
                        sha256_before=cand.sha256,
                        sha256_after=new_sha,
                        details={"asset_id": str(cand.id)},
                        reversible=False,
                    )
                )
                await db.commit()
                return cand

    # Brand new asset
    asset = Asset(
        root_id=root.id,
        full_path=full_path,
        filename=file_path.name,
        ext=file_path.suffix.lower(),
        mime_type=guess_mime_type(file_path),
        size_bytes=stat.st_size,
        fast_hash=fast_hash,
        status=AssetStatus.NEW,
        work_level=level.value,
        file_created_at=ctime,
        file_modified_at=mtime,
        last_seen_at=now,
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    await detect_exact_duplicates(db, asset)
    return asset


def _walk_root_files(
    root_path: Path,
    ignore_globs: list[str],
    is_project_container: bool,
    level_of: Callable[[Path], WorkLevel] | None = None,
    unreadable: list[tuple[Path, str]] | None = None,
) -> tuple[list[tuple[Path, WorkLevel]], int]:
    """Walk a watched root in a worker thread, pruning ignored, skipped and repo subtrees.

    Returns each file with its folder's work level. Folders that cannot be read are
    added to `unreadable` with the reason, instead of being skipped silently.
    """
    discovered: list[tuple[Path, WorkLevel]] = []
    skipped_repos = 0

    walk_base = openable_path(root_path, always=True)

    def _plain(walked: str) -> Path:
        return root_path / Path(walked).relative_to(walk_base)

    def _on_error(err: OSError) -> None:
        if unreadable is not None:
            unreadable.append((_plain(err.filename or str(walk_base)), err.strerror or str(err)))

    for dirpath, dirnames, filenames in os.walk(walk_base, onerror=_on_error):
        current_dir = _plain(dirpath)
        level = level_of(current_dir) if level_of else WorkLevel.FULL
        if level == WorkLevel.SKIP:
            dirnames[:] = []
            continue
        dirnames[:] = [
            d for d in dirnames if not should_ignore(current_dir / d, root_path, ignore_globs)
        ]

        target_files = filenames
        if (
            is_project_container
            and current_dir != root_path
            and is_project_repo_root(Path(dirpath))
        ):
            skipped_repos += 1
            dirnames[:] = []  # Do not descend into src/build/etc.
            target_files = [
                f for f in filenames if f.lower().startswith("readme") or f.endswith(".md")
            ]

        for fname in target_files:
            fpath = current_dir / fname
            if not should_ignore(fpath, root_path, ignore_globs):
                discovered.append((fpath, level))
    return discovered, skipped_repos


async def reconcile_root(db: AsyncSession, root: WatchedRoot) -> dict[str, int]:
    """Full reconciliation pass: indexes new/changed files, recovers renames, flags MISSING files."""
    root_path = Path(root.root_path)
    if not await asyncio.to_thread(root_path.exists):
        logger.warning("Watched root does not exist on disk: %s", root_path)
        return {"scanned": 0, "missing": 0, "skipped_repos": 0}

    state = await asyncio.to_thread(check_marker, root_path, str(root.id))
    if state == "missing" and root.last_reconciled_at is None:
        await asyncio.to_thread(write_marker, root_path, str(root.id))
    elif state != "ok":
        from app.db.models_incidents import IncidentSeverity
        from app.services.incidents import record_incident

        await record_incident(
            service="watcher",
            severity=IncidentSeverity.ERROR,
            error_code="ROOT_NOT_RECOGNISED",
            message=f"Folder '{root.name}' is not recognised (its marker is {state}). Nothing was scanned or marked missing.",
            context={"root_id": str(root.id), "marker": state},
        )
        return {"scanned": 0, "missing": 0, "skipped_repos": 0, "blocked": 1}

    unreadable: list[tuple[Path, str]] = []
    discovered_files, skipped_repos = await asyncio.to_thread(
        _walk_root_files,
        root_path,
        list(root.ignore_globs or []),
        bool(root.is_project_container),
        lambda folder: root_folder_level(root, folder),
        unreadable,
    )
    if unreadable:
        from app.db.models_incidents import IncidentSeverity
        from app.services.incidents import record_incident

        await record_incident(
            service="watcher",
            severity=IncidentSeverity.WARNING,
            error_code="SCAN_FOLDERS_SKIPPED",
            message=(
                f"{len(unreadable)} folder(s) in '{root.name}' could not be read and were skipped "
                f"(first: {unreadable[0][0]}, {unreadable[0][1]}). Their files stay as they were."
            ),
            context={"root_id": str(root.id), "skipped_folders": len(unreadable)},
        )

    seen_paths: set[str] = set()
    scanned = 0
    now = datetime.now(UTC)

    for fpath, level in discovered_files:
        seen_paths.add(str(fpath.resolve()))
        await upsert_single_file(db, root, fpath, level)
        scanned += 1

    # Flag tracked non-quarantined files that disappeared from disk as MISSING
    tracked = list(
        (
            await db.scalars(
                select(Asset).where(
                    Asset.root_id == root.id,
                    Asset.status.notin_(
                        {AssetStatus.QUARANTINED, AssetStatus.MISSING, AssetStatus.ARCHIVED}
                    ),
                )
            )
        ).all()
    )
    missing_count = 0
    unreadable_dirs = [folder.resolve() for folder, _ in unreadable]
    for asset in tracked:
        if asset.full_path not in seen_paths:
            if any(Path(asset.full_path).is_relative_to(folder) for folder in unreadable_dirs):
                continue  # its folder could not be read, so nothing is known about the file
            if await asyncio.to_thread(openable_path(asset.full_path).exists):
                continue  # still on disk, now in a skipped or ignored folder: keep it as it was
            asset.status = AssetStatus.MISSING
            asset.missing_since = now
            missing_count += 1

    root.last_reconciled_at = now
    await db.commit()
    return {"scanned": scanned, "missing": missing_count, "skipped_repos": skipped_repos}
