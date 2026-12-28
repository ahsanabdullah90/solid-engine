from __future__ import annotations

import enum
import os
import shutil
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetStatus, AuditLog, WatchedRoot
from app.services.hashing import compute_sha256, openable_path


class SafeExecutionError(RuntimeError):
    """Raised when a filesystem operation fails safety or hash verification."""


class MoveConflictPolicy(str, enum.Enum):
    SKIP = "skip"
    RENAME_NEW = "rename_new"
    RENAME_EXISTING = "rename_existing"
    QUARANTINE_EXISTING = "quarantine_existing"


LOCK_RETRIES = 3
LOCK_RETRY_SECONDS = 0.3
# A file name holds 255 bytes of UTF-8 on Linux. Windows allows at least as much, so this suits both.
NAME_MAX_BYTES = 255


def _name_bytes(text: str) -> int:
    # surrogatepass: Linux names can hold bytes that are not text, and they must still be measurable.
    return len(text.encode("utf-8", "surrogatepass"))


def fit_name(stem: str, suffix: str = "", *, before: str = "", after: str = "") -> str:
    """`before + stem + after + suffix`, with the stem cut between characters if that is too long."""
    if _name_bytes(suffix) > 32:  # not really an extension
        stem, suffix = stem + suffix, ""
    room = NAME_MAX_BYTES - _name_bytes(before + after + suffix)
    if _name_bytes(stem) > room:
        while stem and _name_bytes(stem) > room:
            stem = stem[:-1]
        if not after and not suffix:
            stem = stem.rstrip(" .")  # Windows drops these from the end of a name
    return f"{before}{stem}{after}{suffix}"


def temp_name(name: str, ending: str, *, before: str = "") -> str:
    """A temporary name for `name`. A cut one gets a random part, so two can never be the same."""
    full = f"{before}{name}{ending}"
    if _name_bytes(full) <= NAME_MAX_BYTES:
        return full
    return fit_name(name, before=before, after=f".{uuid.uuid4().hex}{ending}")


def prefixed_name(prefix: str, name: str) -> str:
    """`prefix + name`, keeping the prefix and the extension whole."""
    return fit_name(Path(name).stem, Path(name).suffix, before=prefix)


def _exists(path: Path) -> bool:
    return openable_path(path).exists()


def _retry_locked(action: Callable[[], None]) -> None:
    """Run a file action, trying again briefly while another program holds the file."""
    for attempt in range(1, LOCK_RETRIES + 1):
        try:
            action()
            return
        except PermissionError:
            if attempt == LOCK_RETRIES:
                raise
            time.sleep(LOCK_RETRY_SECONDS)


def _unique_destination(dest: Path) -> Path:
    if not _exists(dest):
        return dest
    stem, suffix = dest.stem, dest.suffix
    counter = 1
    while True:
        candidate = dest.with_name(fit_name(stem, suffix, after=f"_{counter}"))
        if not _exists(candidate):
            return candidate
        counter += 1


def _copy_then_remove(src: Path, dest: Path, sha_before: str) -> None:
    """Move to another drive: copy, verify the hash, then remove the source."""
    tmp_dest = openable_path(dest.with_name(temp_name(dest.name, ".solid_tmp", before=".")))
    source, target = openable_path(src), openable_path(dest)
    try:
        shutil.copy2(source, tmp_dest)
        if compute_sha256(tmp_dest) != sha_before:
            raise SafeExecutionError(
                "Cross-device copy hash mismatch; aborted without removing source."
            )
        os.replace(tmp_dest, target)
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        raise
    try:
        _retry_locked(source.unlink)
    except OSError:
        # The original stays, so take back our own copy, but only while the original is proven intact.
        if compute_sha256(src) == sha_before:
            target.unlink(missing_ok=True)
        raise


def _verified_move(src: Path, dest: Path) -> tuple[str, str]:
    """Move a file safely with pre/post SHA-256 verification and zero-overwrite guarantee."""
    if not _exists(src):
        raise SafeExecutionError(f"Source file does not exist: {src}")

    sha_before = compute_sha256(src)
    if not sha_before:
        raise SafeExecutionError(
            f"Could not read '{src.name}' to compute its SHA-256. It may be open in another "
            "program. Nothing was moved."
        )

    if _exists(dest):
        raise SafeExecutionError(f"Destination already exists: {dest}")

    try:
        openable_path(dest.parent).mkdir(parents=True, exist_ok=True)
        try:
            # Fast atomic rename when on the same filesystem
            _retry_locked(lambda: os.replace(openable_path(src), openable_path(dest)))
        except PermissionError:
            raise  # locked or not allowed: copying would only leave a second file behind
        except OSError:
            _copy_then_remove(src, dest, sha_before)
    except PermissionError as exc:
        raise SafeExecutionError(
            f"Could not move '{src.name}': it is open in another program, or the folder does not "
            "allow it. The original is still in its place. Close the file and try again."
        ) from exc
    except OSError as exc:
        raise SafeExecutionError(
            f"Could not move '{src.name}': {exc.strerror or exc}. The original is still in its place."
        ) from exc

    sha_after = compute_sha256(dest)
    if sha_after != sha_before:
        raise SafeExecutionError(f"Post-move hash mismatch for {dest}")
    return sha_before, sha_after


class SafeExecutor:
    """Deterministic, hash-verified file mover, quarantine vault, and rollback engine."""

    @staticmethod
    async def move_asset(
        db: AsyncSession,
        asset: Asset,
        destination_path: str | Path,
        *,
        proposal_id: uuid.UUID | None = None,
        reason: str = "Approved move",
        conflict_policy: MoveConflictPolicy | str = MoveConflictPolicy.RENAME_NEW,
    ) -> AuditLog | None:
        policy = (
            conflict_policy
            if isinstance(conflict_policy, MoveConflictPolicy)
            else MoveConflictPolicy(conflict_policy)
        )
        src = Path(asset.full_path)
        if not _exists(src):
            raise SafeExecutionError(f"Source file does not exist: {src}")

        target_dest = Path(destination_path).expanduser().resolve()
        displaced_info: dict[str, str] | None = None
        set_aside: tuple[Path, AuditLog] | None = None  # where it went, and its record

        if _exists(target_dest) and target_dest != src.resolve():
            if policy == MoveConflictPolicy.SKIP:
                return None
            if policy == MoveConflictPolicy.RENAME_NEW:
                dest = _unique_destination(target_dest)
            elif policy == MoveConflictPolicy.RENAME_EXISTING:
                displaced_dest = _unique_destination(target_dest)
                disp_before, disp_after = _verified_move(target_dest, displaced_dest)
                record = AuditLog(
                    proposal_id=proposal_id,
                    action_type="MOVE",
                    source_path=str(target_dest),
                    dest_path=str(displaced_dest),
                    sha256_before=disp_before,
                    sha256_after=disp_after,
                    details={
                        "reason": "Conflict displacement (rename_existing)",
                        "trigger_asset_id": str(asset.id),
                    },
                    reversible=True,
                )
                set_aside = (displaced_dest, record)
                displaced_info = {
                    "action": "renamed_existing",
                    "original_path": str(target_dest),
                    "new_path": str(displaced_dest),
                    "sha256": disp_after,
                }
                dest = target_dest
            else:
                # QUARANTINE_EXISTING
                root = (
                    await db.get(WatchedRoot, asset.root_id)
                    if getattr(asset, "root_id", None)
                    else None
                )
                base_dir = Path(root.root_path) if root else target_dest.parent
                date_bucket = datetime.now(UTC).strftime("%Y-%m-%d")
                quarantine_dir = base_dir / settings.quarantine_dir_name / date_bucket
                q_dest = _unique_destination(
                    quarantine_dir
                    / prefixed_name(f"conflict_{uuid.uuid4().hex[:8]}_", target_dest.name)
                )
                q_before, q_after = _verified_move(target_dest, q_dest)
                record = AuditLog(
                    proposal_id=proposal_id,
                    action_type="QUARANTINE",
                    source_path=str(target_dest),
                    dest_path=str(q_dest),
                    sha256_before=q_before,
                    sha256_after=q_after,
                    details={
                        "reason": "Conflict displacement (quarantine_existing)",
                        "trigger_asset_id": str(asset.id),
                    },
                    reversible=True,
                )
                set_aside = (q_dest, record)
                displaced_info = {
                    "action": "quarantined_existing",
                    "original_path": str(target_dest),
                    "quarantine_path": str(q_dest),
                    "sha256": q_after,
                }
                dest = target_dest
        else:
            dest = target_dest

        try:
            sha_before, sha_after = _verified_move(src, dest)
        except Exception:
            if set_aside is not None:
                try:
                    _verified_move(set_aside[0], target_dest)
                except Exception:
                    # It stays where it is, but never without a record to undo it from.
                    db.add(set_aside[1])
                    await db.commit()
            raise
        if set_aside is not None:
            db.add(set_aside[1])

        old_path = asset.full_path
        asset.full_path = str(dest)
        asset.filename = dest.name
        asset.ext = dest.suffix.lower()
        asset.sha256 = sha_after

        details: dict[str, object] = {
            "asset_id": str(asset.id),
            "reason": reason,
            "conflict_policy": policy.value,
        }
        if displaced_info is not None:
            details["displaced_existing"] = displaced_info

        log = AuditLog(
            proposal_id=proposal_id,
            action_type="MOVE",
            source_path=old_path,
            dest_path=str(dest),
            sha256_before=sha_before,
            sha256_after=sha_after,
            details=details,
            reversible=True,
        )
        db.add(log)
        await db.commit()
        await db.refresh(log)
        return log

    @staticmethod
    async def quarantine_asset(
        db: AsyncSession,
        asset: Asset,
        *,
        reason: str = "Duplicate quarantined",
        proposal_id: uuid.UUID | None = None,
    ) -> AuditLog:
        """Soft-delete a file into <root>/.solid_quarantine/YYYY-MM-DD/ with full rollback metadata."""
        root = await db.get(WatchedRoot, asset.root_id)
        base_dir = Path(root.root_path) if root else Path(asset.full_path).parent
        date_bucket = datetime.now(UTC).strftime("%Y-%m-%d")
        quarantine_dir = base_dir / settings.quarantine_dir_name / date_bucket
        dest = _unique_destination(quarantine_dir / prefixed_name(f"{asset.id}_", asset.filename))

        src = Path(asset.full_path)
        sha_before, sha_after = _verified_move(src, dest)

        old_path = asset.full_path
        prev_status = asset.status.value
        asset.full_path = str(dest)
        asset.status = AssetStatus.QUARANTINED
        asset.quarantined_at = datetime.now(UTC)
        asset.sha256 = sha_after

        log = AuditLog(
            proposal_id=proposal_id,
            action_type="QUARANTINE",
            source_path=old_path,
            dest_path=str(dest),
            sha256_before=sha_before,
            sha256_after=sha_after,
            details={
                "asset_id": str(asset.id),
                "reason": reason,
                "previous_status": prev_status,
            },
            reversible=True,
        )
        db.add(log)
        await db.commit()
        await db.refresh(log)
        return log

    @staticmethod
    async def rollback_audit_log(db: AsyncSession, audit_id: uuid.UUID) -> AuditLog:
        """Restore a previously moved or quarantined file back to its original path."""
        entry = await db.get(AuditLog, audit_id)
        if not entry:
            raise SafeExecutionError("Audit log entry not found.")
        if not entry.reversible or entry.reverted_at is not None:
            raise SafeExecutionError("Audit entry is not reversible or has already been reverted.")
        if not entry.source_path or not entry.dest_path:
            raise SafeExecutionError("Audit entry lacks source or destination path.")

        current_loc = Path(entry.dest_path)
        if not _exists(current_loc):
            raise SafeExecutionError(f"Cannot rollback; file missing at {current_loc}")

        current_sha = compute_sha256(current_loc)
        if entry.sha256_after and current_sha != entry.sha256_after:
            raise SafeExecutionError("File changed after original action; aborting rollback.")

        restore_loc = _unique_destination(Path(entry.source_path))
        sha_before, sha_after = _verified_move(current_loc, restore_loc)

        asset_id_str = (entry.details or {}).get("asset_id")
        if asset_id_str:
            asset = await db.get(Asset, uuid.UUID(asset_id_str))
            if asset:
                asset.full_path = str(restore_loc)
                asset.filename = restore_loc.name
                asset.ext = restore_loc.suffix.lower()
                prev_status = (entry.details or {}).get("previous_status")
                asset.status = AssetStatus(prev_status) if prev_status else AssetStatus.INDEXED
                asset.quarantined_at = None

        entry.reverted_at = datetime.now(UTC)
        rollback_log = AuditLog(
            proposal_id=entry.proposal_id,
            action_type="ROLLBACK",
            source_path=entry.dest_path,
            dest_path=str(restore_loc),
            sha256_before=sha_before,
            sha256_after=sha_after,
            details={"reverted_audit_id": str(entry.id), "asset_id": asset_id_str},
            reversible=False,
        )
        db.add(rollback_log)
        await db.commit()
        await db.refresh(rollback_log)
        return rollback_log
