from __future__ import annotations

import asyncio
import logging
import os
import stat as stat_module
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.change_time import record_without_a_change
from app.db.models import Asset, AssetLink, AssetStatus, AuditLog, WatchedRoot
from app.db.session import AsyncSessionLocal, engine
from app.modules.duplicates.dedup import detect_exact_duplicates
from app.services import storage_volumes
from app.services.hashing import (
    compute_fast_hash,
    compute_sha256,
    guess_mime_type,
    in_a_bin,
    in_database_folder,
    is_database_folder,
    is_online_only,
    is_project_repo_root,
    openable_path,
    should_ignore,
)
from app.services.module_state import is_on_after_saving, mark_skipped
from app.services.privacy import (
    RELEASED,
    folder_forms,
    keep_private_after_move,
    lies_in,
    note_held_copies,
)
from app.services.root_marker import check_marker, write_marker
from app.services.workload import WorkLevel, file_level, root_folder_level

logger = logging.getLogger(__name__)


def _utc_from_ts(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC)


def mark_missing(asset: Asset, now: datetime) -> None:
    """Flag a vanished file, remembering the status it had."""
    if asset.status != AssetStatus.MISSING:
        asset.status_before_missing = asset.status
        asset.status = AssetStatus.MISSING
        asset.missing_since = now


async def _restore_status(db: AsyncSession, asset: Asset, list_only: bool) -> None:
    """Give a found file the status it had before it vanished."""
    status = asset.status_before_missing
    if status is None:  # flagged missing before the status was saved
        if await db.scalar(select(AssetLink.id).where(AssetLink.asset_id == asset.id).limit(1)):
            status = AssetStatus.LINKED
        elif asset.text_source is None and not list_only:
            status = AssetStatus.NEW
        else:
            status = AssetStatus.INDEXED
    asset.status = status
    asset.status_before_missing = None
    asset.missing_since = None


def _sha256_if_unchanged(full_path: str, size: int, modified: datetime | None) -> str | None:
    """SHA-256 of the file as recorded, or None if it may not or cannot be read."""

    def _as_recorded() -> bool:
        try:
            st = openable_path(full_path).stat()
        except OSError:
            return False
        if is_online_only(st) and not settings.read_online_only_files:
            return False  # opening a cloud placeholder would download it
        return (
            stat_module.S_ISREG(st.st_mode)
            and st.st_size == size
            and _utc_from_ts(st.st_mtime) == modified
        )

    if not _as_recorded():
        return None  # a changed file is picked up by the next scan and read again
    sha = compute_sha256(full_path)
    return sha if _as_recorded() else None


async def fill_sha256(asset: Asset) -> bool:
    """Record the SHA-256 of a file the app may open, so a later rename is recognised.

    Listed and cloud-only files are never opened. A file with no fast_hash could not be read
    when listed: the scan retries it, so it is left alone here. The caller commits.
    """
    if asset.sha256 or not asset.fast_hash:
        return False
    if asset.work_level == WorkLevel.LIST.value or asset.text_source == "cloud_only":
        return False
    sha = await asyncio.to_thread(
        _sha256_if_unchanged, asset.full_path, asset.size_bytes, asset.file_modified_at
    )
    asset.sha256 = sha
    return sha is not None


def _is_gone(full_path: str) -> bool:
    """True only when the disk says there is nothing at the path (not merely unreadable)."""
    try:
        openable_path(full_path).stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _has_left(old_path: str, current: WatchedRoot, roots: list[WatchedRoot]) -> bool:
    """True if the file is no longer at its old path and the place it was in can be looked at.

    A drive that is unplugged or a network that is away shows nothing at the path either: what
    turns up elsewhere is then a copy, and the old record stays where it is.
    """
    if not _is_gone(old_path):
        return False
    holding = [r for r in roots if lies_in(old_path, folder_forms([r.root_path]))]
    if not holding:
        return openable_path(Path(old_path).parent).is_dir()
    home = max(holding, key=lambda r: len(Path(r.root_path).parts))
    if home.id == current.id:
        return True
    state = check_marker(Path(home.root_path), str(home.id))
    if state == "missing" and home.last_reconciled_at is None:  # never scanned, so never marked
        return openable_path(Path(old_path).parent).is_dir()
    return state == "ok"


async def _back_to_private(db: AsyncSession, asset: Asset, root: WatchedRoot) -> None:
    """A private folder inside another one takes its records back: the folder around it listed
    them while this one was off. Only ever towards the private folder."""
    if asset.root_id == root.id or not root.local_only:
        return
    own = await db.get(WatchedRoot, asset.root_id)
    if own is not None and await asyncio.to_thread(
        lambda: lies_in(root.root_path, folder_forms([own.root_path]))
    ):
        asset.root_id = root.id


async def _folder_there(db: AsyncSession, full_path: str) -> bool:
    """For a record that points outside the scanned folder (filed there from intake): whether
    its folder can be looked into now. A drive that is out says nothing about the file."""
    roots = (await db.scalars(select(WatchedRoot))).all()

    def look() -> bool:
        holding = [r for r in roots if lies_in(full_path, folder_forms([r.root_path]))]
        if holding:
            deepest = max(holding, key=lambda r: len(Path(r.root_path).parts))
            state = check_marker(Path(deepest.root_path), str(deepest.id))
            if state == "missing" and deepest.last_reconciled_at is None:  # no mark yet
                return Path(deepest.root_path).is_dir()
            return state == "ok"
        return openable_path(Path(full_path).parent).is_dir()

    return await asyncio.to_thread(look)


async def _follow_to_folder(
    db: AsyncSession, asset: Asset, root: WatchedRoot, old_path: str
) -> None:
    """The record of a file moved in from another folder now belongs to this one.

    Not when its folder is private (it stays private), nor when the owner released the file by
    name, which is kept with the folder it was released into.
    """
    if asset.root_id == root.id:
        return
    if await asyncio.to_thread(lambda: lies_in(old_path, folder_forms([root.root_path]))):
        return  # the app moved it here earlier: a rename inside this folder
    own = await db.get(WatchedRoot, asset.root_id)
    if own is None or own.local_only or own.is_intake:
        return
    released = select(AuditLog.id).where(
        AuditLog.action_type == RELEASED,
        AuditLog.reverted_at.is_(None),
        AuditLog.details["asset_id"].astext == str(asset.id),
    )
    if await db.scalar(released.limit(1)) is None:
        asset.root_id = root.id


async def _find_renamed(
    db: AsyncSession,
    root: WatchedRoot,
    file_path: Path,
    full_path: str,
    size: int,
    fast_hash: str | None,
) -> Asset | None:
    """The tracked file that now lives at `full_path`: same content, old path empty.

    It may come from any watched folder, also a paused one. The old row need not be flagged MISSING yet: a scan lists new paths before it flags
    vanished ones, and the watcher may report the new name before the old one is gone.
    """
    if not fast_hash or size <= 0:
        return None
    rows = (
        await db.execute(
            select(Asset.id, Asset.full_path, Asset.filename, Asset.sha256).where(
                Asset.size_bytes == size,
                Asset.fast_hash == fast_hash,
                Asset.sha256.is_not(None),
                Asset.status.notin_({AssetStatus.QUARANTINED, AssetStatus.ARCHIVED}),
            )
        )
    ).all()
    if not rows:
        return None
    roots = list((await db.scalars(select(WatchedRoot))).all())
    gone = [row for row in rows if await asyncio.to_thread(_has_left, row.full_path, root, roots)]
    if not gone:
        return None
    sha = await asyncio.to_thread(compute_sha256, file_path)
    matches = sorted(
        (row for row in gone if row.sha256 == sha),
        # Among identical files prefer the same name (moved), then the same folder (renamed).
        key=lambda row: (
            row.filename != file_path.name,
            Path(row.full_path).parent != Path(full_path).parent,
        ),
    )
    for row in matches:
        asset = await db.get(Asset, row.id, with_for_update=True, populate_existing=True)
        if asset is not None and asset.full_path == row.full_path:
            return asset
    return None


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
    if await asyncio.to_thread(in_database_folder, file_path, root_path):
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
        await _back_to_private(db, asset, root)
        changed = asset.size_bytes != stat.st_size or asset.file_modified_at != mtime
        # A file that was only listed is read once its folder's level is raised.
        raised = not list_only and asset.work_level == WorkLevel.LIST.value
        if not (changed or raised or list_only) and asset.fast_hash is None:
            # It could not be read before (open in another program): try again on every scan.
            raised = await asyncio.to_thread(compute_fast_hash, file_path) is not None
        if asset.status == AssetStatus.MISSING:
            await _restore_status(db, asset, list_only)
        if changed or raised:
            await note_held_copies(db, [asset])  # while the record still tells the old content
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
                await db.flush()
                await note_held_copies(db, [asset])
        elif list_only and asset.status == AssetStatus.NEW:
            asset.status = AssetStatus.INDEXED  # its level was lowered before it was read
        if db.is_modified(asset):
            asset.work_level = level.value
            asset.last_seen_at = now
        else:  # seeing a file again is not a change to it
            await record_without_a_change(db, asset, work_level=level.value, last_seen_at=now)
        await db.commit()
        if (changed or raised) and not list_only:
            await _find_exact_duplicates(db, asset)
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
        if not await _add_new(db, asset):
            return await db.scalar(select(Asset).where(Asset.full_path == full_path))
        return asset

    # New path on disk: check if this is an externally moved or renamed file
    fast_hash = await asyncio.to_thread(compute_fast_hash, file_path)
    moved = await _find_renamed(db, root, file_path, full_path, stat.st_size, fast_hash)
    if moved is not None:
        old_path = moved.full_path
        moved.full_path = full_path
        await _follow_to_folder(db, moved, root, old_path)
        await keep_private_after_move(db, moved, old_path, full_path)
        moved.filename = file_path.name
        moved.ext = file_path.suffix.lower()
        moved.mime_type = guess_mime_type(file_path)
        moved.file_modified_at = mtime
        moved.last_seen_at = now
        moved.work_level = level.value
        if moved.status == AssetStatus.MISSING:
            await _restore_status(db, moved, list_only)
        db.add(
            AuditLog(
                action_type="EXTERNAL_MOVE_DETECTED",
                source_path=old_path,
                dest_path=full_path,
                sha256_before=moved.sha256,
                sha256_after=moved.sha256,
                details={"asset_id": str(moved.id)},
                reversible=False,
            )
        )
        await db.commit()
        return moved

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
    if not await _add_new(db, asset):
        return await db.scalar(select(Asset).where(Asset.full_path == full_path))
    await note_held_copies(db, [asset])
    await db.commit()
    await _find_exact_duplicates(db, asset)
    return asset


async def _add_new(db: AsyncSession, asset: Asset) -> bool:
    """Save a new row. False when another scan or the watcher listed the same path just now."""
    try:
        async with db.begin_nested():  # only this row is undone, the session stays usable
            db.add(asset)
    except IntegrityError:
        return False
    await db.commit()
    await db.refresh(asset)
    return True


async def _find_exact_duplicates(db: AsyncSession, asset: Asset) -> None:
    if await is_on_after_saving(db, "duplicates"):
        await detect_exact_duplicates(db, asset)
    else:
        mark_skipped(asset, "duplicates")  # the catch-up compares it
        await db.commit()


def _walk_root_files(
    root_path: Path,
    ignore_globs: list[str],
    is_project_container: bool,
    level_of: Callable[[Path], WorkLevel] | None = None,
    unreadable: list[tuple[Path, str]] | None = None,
    databases: list[Path] | None = None,
) -> tuple[list[tuple[Path, WorkLevel]], int]:
    """Walk a watched root in a worker thread, pruning ignored, skipped and repo subtrees.

    Returns each file with its folder's work level. Folders that cannot be read are
    added to `unreadable` with the reason, instead of being skipped silently; database
    folders are not walked, and are added to `databases`.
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
        if "PG_VERSION" in filenames and is_database_folder(Path(dirpath)):
            if databases is not None:
                databases.append(current_dir)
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


async def _scan_alerts(root_id: str, *, resolve: bool = False) -> bool:
    """Whether an alert about a failed scan of this folder is open; `resolve` closes them.

    In a session of its own, since the scan's may be broken. Never fails a scan by itself.
    """
    from app.db.models_incidents import SystemIncident

    try:
        async with AsyncSessionLocal() as session:
            rows = await session.scalars(
                select(SystemIncident).where(
                    SystemIncident.error_code == "SCAN_FAILED",
                    SystemIncident.resolved_at.is_(None),
                )
            )
            ours = [row for row in rows if (row.context or {}).get("root_id") == root_id]
            if resolve and ours:
                for row in ours:
                    row.resolved_at = datetime.now(UTC)
                await session.commit()
            return bool(ours)
    except Exception as exc:
        logger.warning("The alerts of a folder scan could not be read: %s", type(exc).__name__)
        return False


async def reconcile_root(db: AsyncSession, root: WatchedRoot) -> dict[str, int]:
    """Scan one folder, one scan per folder at a time, whichever part of the app asks.

    A second scan is told that one is running. A scan that fails leaves an alert.
    """
    name, root_id = root.name, str(root.id)
    key = func.hashtext(f"scan:{root_id}")
    async with engine.connect() as connection:  # the lock lives as long as this connection
        # No open transaction while the scan runs.
        held = await connection.execution_options(isolation_level="AUTOCOMMIT")
        if not await held.scalar(select(func.pg_try_advisory_lock(key))):
            return {"scanned": 0, "missing": 0, "skipped_repos": 0, "already_running": 1}
        try:
            found = await _reconcile(db, root)
        except Exception as exc:
            from app.db.models_incidents import IncidentSeverity
            from app.services.incidents import record_incident

            # The night's scan is tried again every hour: one open alert a folder, not one a try.
            if not await _scan_alerts(root_id):
                await record_incident(
                    service="watcher",
                    severity=IncidentSeverity.ERROR,
                    error_code="SCAN_FAILED",
                    message=f"The scan of folder '{name}' stopped before it finished. "
                    "Scan it again.",
                    exc=exc,
                    context={"root_id": root_id},
                    names=[name],
                )
            raise
        else:
            await _scan_alerts(root_id, resolve=True)
            return found
        finally:
            await held.scalar(select(func.pg_advisory_unlock(key)))


async def _reconcile(db: AsyncSession, root: WatchedRoot) -> dict[str, int]:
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
            names=[root.name],
        )
        return {"scanned": 0, "missing": 0, "skipped_repos": 0, "blocked": 1}

    # The marker was recognised (or just written): this is the folder's disk.
    identity = await asyncio.to_thread(storage_volumes.drive_identity, root_path)
    unreadable: list[tuple[Path, str]] = []
    databases: list[Path] = []
    discovered_files, skipped_repos = await asyncio.to_thread(
        _walk_root_files,
        root_path,
        list(root.ignore_globs or []),
        bool(root.is_project_container),
        lambda folder: root_folder_level(root, folder),
        unreadable,
        databases,
    )
    if databases:
        from app.db.models_incidents import IncidentSeverity
        from app.services.incidents import record_incident

        await record_incident(
            service="watcher",
            severity=IncidentSeverity.WARNING,
            error_code="SCAN_DATABASE_SKIPPED",
            message=(
                f"{len(databases)} database folder(s) in '{root.name}' were skipped, as their "
                f"files are not documents (first: {databases[0]})."
            ),
            context={"root_id": str(root.id), "skipped_folders": len(databases)},
            names=[root.name],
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
            names=[root.name],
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
    inside = await asyncio.to_thread(folder_forms, [root.root_path])
    for asset in tracked:
        if asset.full_path not in seen_paths:
            if any(Path(asset.full_path).is_relative_to(folder) for folder in unreadable_dirs):
                continue  # its folder could not be read, so nothing is known about the file
            # A file in a drive's bin was thrown away: it counts as gone.
            if not in_a_bin(asset.full_path) and await asyncio.to_thread(
                openable_path(asset.full_path).exists
            ):
                continue  # still on disk, now in a skipped or ignored folder: keep it as it was
            if not lies_in(asset.full_path, inside) and not await _folder_there(
                db, asset.full_path
            ):
                continue  # elsewhere, and that place cannot be looked into: not known gone
            mark_missing(asset, now)
            missing_count += 1

    root.last_reconciled_at = now
    root.drive_label, root.drive_serial = identity
    await db.commit()
    return {"scanned": scanned, "missing": missing_count, "skipped_repos": skipped_repos}
