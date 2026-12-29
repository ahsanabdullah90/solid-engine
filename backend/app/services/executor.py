from __future__ import annotations

import enum
import os
import shutil
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetLink, AssetStatus, AuditLog, LinkTargetType, WatchedRoot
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


def _is_gone(path: Path) -> bool:
    """True only when the disk says there is nothing at the path (not merely unreadable)."""
    try:
        openable_path(path).stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


async def _records_at(db: AsyncSession, path: Path, other_than: uuid.UUID | None) -> list[Asset]:
    stmt = select(Asset).where(Asset.full_path == str(path), Asset.id != other_than)
    return list(await db.scalars(stmt))


def _give_up_path(record: Asset) -> dict[str, str]:
    """Take a vanished file's record off its path, and say so for the audit entry.

    The new value lies under the old path, which nothing on disk can do while a file is there,
    so a scan still finds the vanished file by its hash. The record is never deleted.
    """
    held = str(record.full_path)
    record.full_path = str(Path(held) / f"gone-{record.id}")
    if record.status not in (AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED):
        record.status = AssetStatus.MISSING
        record.missing_since = datetime.now(UTC)
    return {"asset_id": str(record.id), "path": held}


async def _free_the_name(
    db: AsyncSession, path: Path, moving: uuid.UUID | None, *, there_already: bool = False
) -> list[dict[str, str]]:
    """Before a file takes `path`: the record of a file that is gone from there makes room.

    A record's path is unique, and the record of a vanished file keeps its own.
    `there_already` means the file now at `path` is known to be the one moving.
    """
    free = there_already or _is_gone(path)
    gave_up = [_give_up_path(r) for r in await _records_at(db, path, moving) if free]
    if gave_up:
        await db.flush()  # before another record takes the path
    return gave_up


def _is_the_file(path: Path, sha256: str | None) -> bool:
    return bool(sha256) and _exists(path) and compute_sha256(path) == sha256


def _paired(entry: AuditLog) -> tuple[uuid.UUID, uuid.UUID | None]:
    """(the move, the file it set aside) for a pair, or (the entry, None)."""
    details = entry.details or {}
    if details.get("pair_audit_id"):
        return uuid.UUID(details["pair_audit_id"]), entry.id
    other = details.get("displaced_audit_id")
    return entry.id, uuid.UUID(other) if other else None


async def _locked(db: AsyncSession, audit_id: uuid.UUID) -> AuditLog | None:
    """The entry as it is now, held until the commit: a second undo of it waits here."""
    await db.execute(select(AuditLog.id).where(AuditLog.id == audit_id).with_for_update())
    entry = await db.get(AuditLog, audit_id)
    if entry:
        await db.refresh(entry)  # read again, now that no one else is changing it
    return entry


def _check_not_moved_again(record: Asset | None, *places: Path) -> None:
    """The record of the file must still say what this entry left, or a cut undo's result."""
    if record is not None and Path(record.full_path) not in places:
        raise SafeExecutionError(
            f"Cannot undo: this file has been moved again since, to {record.full_path}. "
            "Undo the later move first."
        )


async def _check_undo(
    db: AsyncSession, entry: AuditLog, *, vacated: Path | None, refill: str | None
) -> bool:
    """Raise with the reason if `entry` cannot be undone. True if the file is already back.

    For a pair: `vacated` is a place that undoing the first half empties, and `refill` is the hash
    of the file that undoing the second half puts where the first one was.
    """
    if not entry.reversible or entry.reverted_at is not None:
        raise SafeExecutionError("Audit entry is not reversible or has already been reverted.")
    if not entry.source_path or not entry.dest_path:
        raise SafeExecutionError("Audit entry lacks source or destination path.")
    now, old = Path(entry.dest_path), Path(entry.source_path)

    details = entry.details or {}
    tracked = details.get("asset_id") or details.get("displaced_asset_id")
    record = await db.get(Asset, uuid.UUID(tracked)) if tracked else None

    # Cut off between the move and its record: the file is in its old place already.
    emptied = not _exists(now) or _is_the_file(now, refill)
    if emptied and old != vacated and _is_the_file(old, entry.sha256_after):
        _check_not_moved_again(record, now, old)
        return True
    if not _exists(now):
        raise SafeExecutionError(f"Cannot undo: the file is no longer at {now}.")
    current = compute_sha256(now)
    if not current:
        raise SafeExecutionError(
            f"Cannot undo: '{now.name}' could not be read. It may be open in another program."
        )
    if entry.sha256_after and current != entry.sha256_after:
        raise SafeExecutionError(f"File changed since it was moved, so it is not undone: {now}")
    if old != vacated and _exists(old):
        raise SafeExecutionError(
            f"Cannot undo: another file is now at {old}. Move or rename it, then undo again."
        )

    _check_not_moved_again(record, now)
    owner = details.get("asset_id") or details.get("trigger_asset_id")
    asset = await db.get(Asset, uuid.UUID(owner)) if owner else None
    root_id = getattr(asset, "root_id", None)
    root = await db.get(WatchedRoot, root_id) if root_id else None
    if root and old.is_relative_to(root.root_path):
        if not openable_path(root.root_path).is_dir():
            # A drive that is not connected: making the folders would put the file elsewhere.
            raise SafeExecutionError(
                f"Cannot undo: the watched folder {root.root_path} is not there. "
                "Is its drive connected?"
            )
    return False


async def _put_back(db: AsyncSession, entry: AuditLog, *, already_back: bool) -> AuditLog:
    """Move the file of a checked entry back and record it. Does not commit."""
    old = Path(str(entry.source_path))
    details = entry.details or {}
    asset_id = details.get("asset_id")
    asset = await db.get(Asset, uuid.UUID(asset_id)) if asset_id else None
    set_aside_id = details.get("displaced_asset_id")
    set_aside = await db.get(Asset, uuid.UUID(set_aside_id)) if set_aside_id else None
    record = asset or set_aside
    moving = record.id if record else None
    gave_up = await _free_the_name(db, old, moving, there_already=already_back)

    if already_back:
        sha_before = sha_after = str(entry.sha256_after)
    else:
        sha_before, sha_after = _verified_move(Path(str(entry.dest_path)), old)

    if set_aside:
        set_aside.full_path = str(old)
    if asset:
        asset.full_path = str(old)
        asset.filename = old.name
        asset.ext = old.suffix.lower()
        previous = details.get("previous_status")
        asset.status = AssetStatus(previous) if previous else AssetStatus.INDEXED
        asset.quarantined_at = None
        link = details.get("link_added")
        if link:
            await db.execute(
                delete(AssetLink).where(
                    AssetLink.asset_id == asset.id,
                    AssetLink.target_type == LinkTargetType(link["target_type"]),
                    AssetLink.target_id == uuid.UUID(link["target_id"]),
                )
            )
            # Filed somewhere else by hand since: it is still linked.
            if await db.scalar(select(AssetLink.id).where(AssetLink.asset_id == asset.id).limit(1)):
                asset.status = AssetStatus.LINKED

    entry.reverted_at = datetime.now(UTC)
    undone = AuditLog(
        proposal_id=entry.proposal_id,
        action_type="ROLLBACK",
        source_path=entry.dest_path,
        dest_path=str(old),
        sha256_before=sha_before,
        sha256_after=sha_after,
        details={"reverted_audit_id": str(entry.id), "asset_id": asset_id},
        reversible=False,
    )
    if gave_up:
        undone.details = {**undone.details, "gave_up_path": gave_up}
    db.add(undone)
    await db.flush()  # before the second half of a pair takes the path this one left
    return undone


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
        link_added: dict[str, str] | None = None,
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
        gave_up: list[dict[str, str]] = []  # records of vanished files moved off a path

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

        followed: list[Asset] = []  # records that went with the file set aside
        if set_aside is not None:
            for row in await _records_at(db, target_dest, asset.id):
                if row.status != AssetStatus.MISSING and row.sha256 in (
                    None,
                    set_aside[1].sha256_before,
                ):
                    row.full_path = str(set_aside[0])
                    set_aside[1].details = {
                        **set_aside[1].details,
                        "displaced_asset_id": str(row.id),
                    }
                    followed.append(row)
                else:
                    gave_up.append(_give_up_path(row))
            await db.flush()
        else:
            gave_up += await _free_the_name(db, dest, asset.id)

        try:
            sha_before, sha_after = _verified_move(src, dest)
        except Exception:
            if set_aside is not None:
                try:
                    _verified_move(set_aside[0], target_dest)
                    for row in followed:
                        row.full_path = str(target_dest)
                except Exception:
                    # It stays where it is, but never without a record to undo it from.
                    db.add(set_aside[1])
                    await db.commit()
            raise
        old_path = asset.full_path
        status = getattr(asset, "status", None)
        previous_status = status.value if status else None
        asset.full_path = str(dest)
        asset.filename = dest.name
        asset.ext = dest.suffix.lower()
        asset.sha256 = sha_after

        details: dict[str, object] = {
            "asset_id": str(asset.id),
            "reason": reason,
            "conflict_policy": policy.value,
            "previous_status": previous_status,
        }
        if link_added:
            details["link_added"] = link_added  # the link this approval makes; undo takes it back
        if displaced_info is not None:
            details["displaced_existing"] = displaced_info
        if gave_up:
            details["gave_up_path"] = gave_up

        log = AuditLog(
            id=uuid.uuid4(),
            proposal_id=proposal_id,
            action_type="MOVE",
            source_path=old_path,
            dest_path=str(dest),
            sha256_before=sha_before,
            sha256_after=sha_after,
            details=details,
            reversible=True,
        )
        if set_aside is not None:  # the two are undone together
            record = set_aside[1]
            record.id = uuid.uuid4()
            record.details = {**record.details, "pair_audit_id": str(log.id)}
            log.details = {**details, "displaced_audit_id": str(record.id)}
            db.add(record)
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
        """Undo a move or quarantine exactly, or refuse and say why.

        The file goes back under its old name, never another one, with the status it had. A move
        that set another file aside is undone together with that file, the moved one first.
        """
        asked = await db.get(AuditLog, audit_id)
        if not asked:
            raise SafeExecutionError("Audit log entry not found.")
        move_id, aside_id = _paired(asked)
        move = await _locked(db, move_id)
        aside = await _locked(db, aside_id) if aside_id else None
        entry = aside if aside_id == audit_id else move
        if entry is None or entry.reverted_at is not None:
            raise SafeExecutionError("Audit entry is not reversible or has already been reverted.")

        todo = [e for e in (move, aside) if e is not None and e.reverted_at is None]
        vacated: Path | None = None
        steps: list[tuple[AuditLog, bool]] = []
        for item in todo:  # everything is checked before anything moves
            refill = aside.sha256_after if aside and item is move else None
            back = await _check_undo(db, item, vacated=vacated, refill=refill)
            steps.append((item, back))
            vacated = None if back else Path(str(item.dest_path))

        undone: dict[uuid.UUID, AuditLog] = {}
        try:
            for item, already_back in steps:
                undone[item.id] = await _put_back(db, item, already_back=already_back)
        except SafeExecutionError:
            if undone:
                await db.commit()  # what did move back is recorded
            raise
        await db.commit()
        await db.refresh(undone[audit_id])
        return undone[audit_id]
