from __future__ import annotations

import enum
import errno
import hashlib
import logging
import os
import shutil
import stat
import time
import uuid
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import suggestions
from app.db.models import (
    ActionProposal,
    Asset,
    AssetLink,
    AssetStatus,
    AuditLog,
    Category,
    LinkSource,
    LinkTargetType,
    Project,
    ProposalActionType,
    ProposalStatus,
    WatchedRoot,
)
from app.db.models_cloud import CloudReconciliationRecord, CloudSyncState
from app.db.models_vault import VaultBackend, VaultItem, VaultItemStatus
from app.move_state import sync_folder
from app.services.folder_records import present_place
from app.services.forget import forget_content
from app.services.hashing import compute_sha256, openable_path
from app.services.privacy import keep_private_after_move

logger = logging.getLogger(__name__)

# An entry is written and committed before its file moves. Until the move is recorded it says
# PENDING; if the file never moved it says NOT_DONE. Neither can be undone.
PENDING, NOT_DONE = "_PENDING", "_NOT_DONE"
PENDING_ACTIONS = tuple(
    f"{kind}{PENDING}"
    for kind in (
        "MOVE",
        "QUARANTINE",
        "ROLLBACK",
        "VAULT_SEAL",
        "VAULT_REPLACE",  # a file a vault restore set aside to take its place
        "CLOUD_SAFE_OFFLOAD",
        "VAULT_SEAL_COPY",  # the sealed copy is being written
        "VAULT_UNSEAL",  # a readable copy is being written
    )
)


class SafeExecutionError(RuntimeError):
    """Raised when a filesystem operation fails safety or hash verification."""


class ChangedSinceMove(SafeExecutionError):
    """An undo found other content than was moved. It goes ahead only if the owner accepts it."""

    def __init__(self, message: str, current_sha256: str) -> None:
        super().__init__(message)
        self.current_sha256 = current_sha256


class MovedOutside(SafeExecutionError):
    """The file was moved again outside the app. It goes back only if the owner saw from where."""

    def __init__(self, message: str, current_path: str) -> None:
        super().__init__(message)
        self.current_path = current_path


class MoveConflictPolicy(str, enum.Enum):
    SKIP = "skip"
    RENAME_NEW = "rename_new"
    RENAME_EXISTING = "rename_existing"
    QUARANTINE_EXISTING = "quarantine_existing"


LOCK_RETRIES = 3
LOCK_RETRY_SECONDS = 0.3
# A file name holds 255 bytes of UTF-8 on Linux. Windows allows at least as much, so this suits both.
NAME_MAX_BYTES = 255
# Proposals that only one answer may carry out. A cloud send also uses APPROVED, for itself.
ONE_ANSWER = (ProposalActionType.MOVE, ProposalActionType.LINK)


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


def move_temp(src: Path, dest: Path) -> Path:
    """Where a move to another drive copies to before the file gets its name. Made from both
    paths, so the next start finds the one a cut left, and no file of the owner's is named so."""
    tag = hashlib.sha256(f"{src}\n{dest}".encode(errors="surrogatepass")).hexdigest()[:16]
    return dest.with_name(fit_name(dest.name, before=".", after=f".{tag}.solid_tmp"))


def prefixed_name(prefix: str, name: str) -> str:
    """`prefix + name`, keeping the prefix and the extension whole."""
    return fit_name(Path(name).stem, Path(name).suffix, before=prefix)


def _exists(path: Path) -> bool:
    return openable_path(path).exists()


def _sha_or_refuse(path: Path) -> str:
    if not _exists(path):
        raise SafeExecutionError(f"Source file does not exist: {path}")
    sha = compute_sha256(path)
    if not sha:
        raise SafeExecutionError(
            f"Could not read '{path.name}' to compute its SHA-256. It may be open in another "
            "program. Nothing was moved."
        )
    return sha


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


def rename_new(src: Path, dest: Path) -> None:
    """Rename, never onto a name that is taken, also one taken a moment ago.

    Raises FileExistsError then, and OSError with EXDEV when the two are on different drives.
    """
    if os.name == "nt":
        os.rename(src, dest)  # Windows never replaces an existing file
        return
    try:
        os.link(src, dest, follow_symlinks=False)
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.EXDEV):
            raise
        # No hard links here (exFAT, some network places): a look first is the best there is.
        if os.path.lexists(dest):
            raise FileExistsError(errno.EEXIST, "A file of this name is there", str(dest)) from exc
        os.replace(src, dest)
        return
    try:
        os.unlink(src)
    except OSError:
        os.unlink(dest)  # the second name we just made; the file stays under its own
        raise


def flush_file(path: Path) -> None:
    """Have this file's content on the disk, a read-only one too."""
    mode = stat.S_IMODE(path.stat().st_mode)
    if not mode & stat.S_IWRITE:  # Windows flushes only a file opened for writing
        os.chmod(path, mode | stat.S_IWRITE)
    try:
        with path.open("rb+") as handle:
            os.fsync(handle.fileno())
    finally:
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode)


def _not_on_disk(name: str) -> SafeExecutionError:
    return SafeExecutionError(
        f"'{name}' was not moved: the other drive could not confirm that the copy is saved. "
        "The original is still in its place."
    )


def _copy_then_remove(src: Path, dest: Path, sha_before: str) -> None:
    """Move to another drive: copy, make sure the copy is saved and the original unchanged,
    then remove the source."""
    tmp_dest = openable_path(move_temp(src, dest))
    source, target = openable_path(src), openable_path(dest)
    try:
        shutil.copy2(source, tmp_dest)
        try:
            flush_file(tmp_dest)
        except OSError as exc:
            raise _not_on_disk(src.name) from exc
        if compute_sha256(tmp_dest) != sha_before:
            raise SafeExecutionError(
                "Cross-device copy hash mismatch; aborted without removing source."
            )
        rename_new(tmp_dest, target)
    except Exception:
        _remove_read_only_too(tmp_dest)
        raise
    try:
        try:
            # The new name, and the folders just made for it.
            sync_folder(target.parent)
            sync_folder(target.parent.parent)
        except OSError as exc:
            raise _not_on_disk(src.name) from exc
        # Read once more, right before it goes: it may have been saved again during the copy.
        again = compute_sha256(source)
        if not again:  # a failing disk: our copy may be the only good one, so it stays too
            raise SafeExecutionError(
                f"'{src.name}' was not moved: it could not be read a second time. The original is "
                f"still in its place and a checked copy is at {dest}."
            )
        if again != sha_before:
            raise SafeExecutionError(
                f"'{src.name}' was changed while it was copied, so it was not moved. Try again."
            )
        _retry_locked(lambda: _remove_read_only_too(source))
    except (OSError, SafeExecutionError):
        # Take back our own copy, but only while the original can be read to its end and the
        # copy is ours.
        if compute_sha256(source) and compute_sha256(target) == sha_before:
            _remove_read_only_too(target)
        raise


def _remove_read_only_too(path: Path) -> None:
    """Windows refuses to remove a read-only file, so the mark comes off first, and goes back
    on if the file still cannot be removed. A file that is already gone is left at that."""
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        mode = path.stat().st_mode
        if mode & stat.S_IWRITE:
            raise  # something else holds it
        os.chmod(path, mode | stat.S_IWRITE)
        try:
            path.unlink()
        except OSError:
            os.chmod(path, mode)
            raise


def _verified_move(src: Path, dest: Path, known: str | None = None) -> tuple[str, str]:
    """Move a file safely with pre/post SHA-256 verification and zero-overwrite guarantee.

    `known` is the hash the caller has just read from `src`, so a large file is not read a
    third time. The read after the move still catches a change.
    """
    sha_before = known or _sha_or_refuse(src)

    if _exists(dest):
        raise SafeExecutionError(f"Destination already exists: {dest}")

    try:
        openable_path(dest.parent).mkdir(parents=True, exist_ok=True)
        try:
            # Fast atomic rename when on the same filesystem
            _retry_locked(lambda: rename_new(openable_path(src), openable_path(dest)))
        except (PermissionError, FileExistsError):
            raise  # locked or not allowed: copying would only leave a second file behind
        except OSError:
            _copy_then_remove(src, dest, sha_before)
    except FileExistsError as exc:
        raise SafeExecutionError(f"Destination already exists: {dest}") from exc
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


def _intent(
    kind: str,
    source: Path | str,
    dest: Path | str,
    sha: str | None,
    details: dict[str, Any],
    proposal_id: uuid.UUID | None,
) -> AuditLog:
    return AuditLog(
        id=uuid.uuid4(),
        proposal_id=proposal_id,
        action_type=f"{kind}{PENDING}",
        source_path=str(source),
        dest_path=str(dest),
        sha256_before=sha,
        details=details,
        reversible=False,
    )


async def _write_ahead(db: AsyncSession, rows: list[AuditLog]) -> list[AuditLog]:
    """Commit what is about to move, on its own, before any file does.

    A second session, so the caller's transaction and row locks stay as they are. Returns the
    entries as `db` sees them.
    """
    if not isinstance(db, AsyncSession):  # a test double: one session for both
        for row in rows:
            db.add(row)
        await db.commit()
        return rows
    async with AsyncSession(db.bind, expire_on_commit=False) as journal:
        journal.add_all(rows)
        await journal.commit()
    return [await db.get(AuditLog, row.id) or row for row in rows]


def _done(row: AuditLog, sha_after: str, *, reversible: bool) -> None:
    row.action_type = row.action_type.removesuffix(PENDING)
    row.sha256_after = sha_after
    row.reversible = reversible


def _mark_not_done(row: AuditLog, why: str) -> None:
    if not row.action_type.endswith(PENDING):
        return  # finished already
    row.action_type = row.action_type.removesuffix(PENDING) + NOT_DONE
    row.details = {**row.details, "not_done": why}


async def _close_unmoved(db: AsyncSession, rows: list[AuditLog], why: str) -> None:
    """Close the entries whose file is still where it was. The next start closes any left."""
    try:
        ids = [row.id for row in rows if _exists(Path(str(row.source_path)))]
        if not isinstance(db, AsyncSession):
            for row in rows:
                if row.id in ids:
                    _mark_not_done(row, why)
            await db.commit()
            return
        async with AsyncSession(db.bind, expire_on_commit=False) as journal:
            for row_id in ids:
                if stored := await journal.get(AuditLog, row_id):
                    _mark_not_done(stored, why)
            await journal.commit()
    except Exception:  # the move's own error is the one to report
        logger.warning("Could not close a pending entry", exc_info=True)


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


async def _outside_move(db: AsyncSession, entry: AuditLog, record: Asset, left: str) -> bool:
    """Whether only moves outside the app, as the folder scan saw them, took the file from
    where `entry` left it (`left`, as that place is written now) to where its record says it is."""
    seen = await db.scalars(
        select(AuditLog)
        .where(
            AuditLog.action_type == "EXTERNAL_MOVE_DETECTED",
            AuditLog.details["asset_id"].astext == str(record.id),
            AuditLog.created_at > entry.created_at,
        )
        .order_by(AuditLog.created_at)
    )
    at = left
    for move in seen.all():
        if await present_place(db, str(move.source_path), move.created_at) == at:
            at = await present_place(db, str(move.dest_path), move.created_at)
    return at == record.full_path


def _check_not_moved_again(record: Asset | None, *places: Path) -> None:
    """The record of the file must still say what this entry left, or a cut undo's result."""
    if record is not None and Path(record.full_path) not in places:
        raise SafeExecutionError(
            f"Cannot undo: this file has been moved again since, to {record.full_path}. "
            "Undo the later move first."
        )


async def _check_undo(
    db: AsyncSession,
    entry: AuditLog,
    *,
    vacated: Path | None,
    refill: set[str],
    accepted: set[str],
    accept_path: str | None = None,
    places: tuple[str, str],
) -> tuple[bool, str, Path]:
    """Raise with the reason if `entry` cannot be undone.

    Returns whether the file is already back, the hash of what goes back and where it is now.
    That is the file that was moved, or a changed one whose hash is in `accepted`. A file moved
    again outside the app goes back from there only when `accept_path` names that place.

    For a pair: `vacated` is a place that undoing the first half empties, and `refill` holds the
    hashes the file that undoing the second half puts where the first one was can have.
    """
    if not entry.reversible or entry.reverted_at is not None:
        raise SafeExecutionError("Audit entry is not reversible or has already been reverted.")
    if not entry.source_path or not entry.dest_path:
        raise SafeExecutionError("Audit entry lacks source or destination path.")
    old, now = Path(places[0]), Path(places[1])

    details = entry.details or {}
    tracked = details.get("asset_id") or details.get("displaced_asset_id")
    record = await db.get(Asset, uuid.UUID(tracked)) if tracked else None

    if (
        record is not None
        # Neither half of a pair: it is undone only as it was left.
        and not (details.get("displaced_asset_id") or details.get("displaced_audit_id"))
        and Path(record.full_path) not in (now, old)
        and await _outside_move(db, entry, record, str(now))
    ):
        if accept_path != record.full_path:
            raise MovedOutside(
                f"This file was moved again outside the app. It is now at {record.full_path}",
                record.full_path,
            )
        now = Path(record.full_path)

    ours = accepted | {entry.sha256_after or ""}
    # Cut off between the move and its record: the file is in its old place already.
    emptied = not _exists(now) or (bool(refill) and compute_sha256(now) in refill)
    if emptied and old != vacated and _exists(old):
        held = compute_sha256(old)
        if held and held in ours:
            _check_not_moved_again(record, now, old)
            return True, held, now
    if not _exists(now):
        raise SafeExecutionError(f"Cannot undo: the file is no longer at {now}.")
    current = compute_sha256(now)
    if not current:
        raise SafeExecutionError(
            f"Cannot undo: '{now.name}' could not be read. It may be open in another program."
        )
    if entry.sha256_after and current not in ours:
        raise ChangedSinceMove(
            f"File changed since it was moved, so it is not undone: {now}", current
        )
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
    return False, current, now


async def _put_back(
    db: AsyncSession,
    entry: AuditLog,
    *,
    sha: str,
    already_back: bool,
    now: Path,
    planned: AuditLog | None = None,
    old: Path,
) -> AuditLog:
    """Move the file of a checked entry back and record it. Does not commit.

    `sha` is the hash the file has now: what was moved, or a change the owner accepted.
    """
    details = entry.details or {}
    asset_id = details.get("asset_id")
    asset = await db.get(Asset, uuid.UUID(asset_id)) if asset_id else None
    set_aside_id = details.get("displaced_asset_id")
    set_aside = await db.get(Asset, uuid.UUID(set_aside_id)) if set_aside_id else None
    record = asset or set_aside
    moving = record.id if record else None
    # A file a vault restore replaced goes back to the path its own record still names.
    gave_up = []
    if not details.get("restored_path"):
        gave_up = await _free_the_name(db, old, moving, there_already=already_back)

    if already_back:
        sha_before = sha_after = sha
    else:  # `sha` has just been read from the file
        sha_before, sha_after = _verified_move(now, old, sha)
    changed = bool(entry.sha256_after) and sha != entry.sha256_after

    if set_aside:
        set_aside.full_path = str(old)
    if asset:
        asset.full_path = str(old)
        asset.filename = old.name
        asset.ext = old.suffix.lower()
        previous = details.get("previous_status")
        unread = changed and asset.status == AssetStatus.NEW  # a scan saw it: read it again
        if not unread:
            asset.status = AssetStatus(previous) if previous else AssetStatus.INDEXED
        if changed:
            asset.sha256 = sha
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
            await suggestions.undone(
                db,
                asset.id,
                LinkTargetType(link["target_type"]),
                uuid.UUID(link["target_id"]),
            )
        # "Filed" only when a link is left: the owner may have added or removed one since.
        if not unread and (link or asset.status == AssetStatus.LINKED):
            linked = select(AssetLink.id).where(AssetLink.asset_id == asset.id).limit(1)
            if await db.scalar(linked):
                asset.status = AssetStatus.LINKED
            elif asset.status == AssetStatus.LINKED:
                asset.status = AssetStatus.INBOX

    entry.reverted_at = datetime.now(UTC)
    undone = planned or AuditLog(
        proposal_id=entry.proposal_id,
        action_type="ROLLBACK",
        source_path=str(now),
        dest_path=str(old),
        details={"reverted_audit_id": str(entry.id), "asset_id": asset_id},
        reversible=False,
    )
    _done(undone, sha_after, reversible=False)
    undone.sha256_before = sha_before
    if changed:  # the file that went back is not the one that was moved
        undone.details = {
            **undone.details,
            "content_changed": True,
            "sha256_at_move": entry.sha256_after,
        }
    if gave_up:
        undone.details = {**undone.details, "gave_up_path": gave_up}
    if planned is None:
        db.add(undone)
    await db.flush()  # before the second half of a pair takes the path this one left
    return undone


def free_destination(dest: Path) -> Path:
    """`dest`, or the first free name beside it: what a proposal shows the owner."""
    return _unique_destination(dest)


async def make_the_link(db: AsyncSession, asset: Asset, payload: dict[str, Any]) -> bool:
    """Approving is what files the file, so the link is made here, whatever Rules says.

    False when there is nothing to link to (no target, or it was deleted since).
    """
    try:
        kind = LinkTargetType(payload["target_type"])
        target = uuid.UUID(payload["target_id"])
    except (KeyError, ValueError, TypeError):
        return False
    if not await db.get(Project if kind == LinkTargetType.PROJECT else Category, target):
        return False
    link = await db.scalar(
        select(AssetLink).where(
            AssetLink.asset_id == asset.id,
            AssetLink.target_type == kind,
            AssetLink.target_id == target,
        )
    )
    if link:
        link.verified_by_user = True
    else:
        db.add(
            AssetLink(
                asset_id=asset.id,
                target_type=kind,
                target_id=target,
                confidence=1.0,
                rationale="Approved by user",
                source=LinkSource.USER,
                verified_by_user=True,
            )
        )
    return True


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
        expected_sha256: str | None = None,
        exact_name: bool = False,
        move_set: uuid.UUID | None = None,
    ) -> AuditLog | None:
        """`exact_name` and `expected_sha256` are for a move the owner approved: the file that was
        shown lands under the name that was shown, or nothing moves."""
        policy = (
            conflict_policy
            if isinstance(conflict_policy, MoveConflictPolicy)
            else MoveConflictPolicy(conflict_policy)
        )
        src = Path(asset.full_path)
        if not _exists(src):
            raise SafeExecutionError(f"Source file does not exist: {src}")

        target_dest = Path(destination_path).expanduser().resolve()
        dest = target_dest
        aside: tuple[str, Path, str] | None = None  # kind, where the occupant goes, why
        if _exists(target_dest) and target_dest != src.resolve():
            if exact_name:
                raise SafeExecutionError(
                    f"A file named {target_dest.name} is already in that folder, so nothing was"
                    " moved. Sort it again."
                )
            if policy == MoveConflictPolicy.SKIP:
                return None
            if policy == MoveConflictPolicy.RENAME_NEW:
                dest = _unique_destination(target_dest)
            elif policy == MoveConflictPolicy.RENAME_EXISTING:
                aside = (
                    "MOVE",
                    _unique_destination(target_dest),
                    "Conflict displacement (rename_existing)",
                )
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
                aside = ("QUARANTINE", q_dest, "Conflict displacement (quarantine_existing)")

        sha = _sha_or_refuse(src)
        if expected_sha256 and sha != expected_sha256:
            raise SafeExecutionError(
                f"{src.name} changed after you were asked, so it was not moved. Sort it again."
            )
        old_path = asset.full_path
        status = getattr(asset, "status", None)
        details: dict[str, object] = {
            "asset_id": str(asset.id),
            "reason": reason,
            "conflict_policy": policy.value,
            "previous_status": status.value if status else None,
        }
        if link_added:
            details["link_added"] = link_added  # the link this approval makes; undo takes it back
        if move_set:
            details["move_set"] = str(move_set)
        planned = [_intent("MOVE", old_path, dest, sha, details, proposal_id)]

        followed: list[Asset] = []  # records that go with the file set aside
        stale: list[Asset] = []  # records on its place that are not of that file
        if aside:
            kind, aside_dest, why = aside
            occupant_sha = _sha_or_refuse(target_dest)
            for row in await _records_at(db, target_dest, asset.id):
                ours = row.status != AssetStatus.MISSING and row.sha256 in (None, occupant_sha)
                (followed if ours else stale).append(row)
            aside_details: dict[str, object] = {
                "reason": why,
                "trigger_asset_id": str(asset.id),
                "pair_audit_id": str(planned[0].id),
            }
            if followed:
                aside_details["displaced_asset_id"] = str(followed[0].id)
            planned.insert(
                0,
                _intent(kind, target_dest, aside_dest, occupant_sha, aside_details, proposal_id),
            )
            shown = "renamed_existing" if kind == "MOVE" else "quarantined_existing"
            where = "new_path" if kind == "MOVE" else "quarantine_path"
            planned[1].details = {
                **details,
                "displaced_audit_id": str(planned[0].id),
                "displaced_existing": {
                    "action": shown,
                    "original_path": str(target_dest),
                    where: str(aside_dest),
                    "sha256": occupant_sha,
                },
            }

        planned = await _write_ahead(db, planned)
        log = planned[-1]
        set_aside = planned[0] if aside else None

        gave_up: list[dict[str, str]] = []  # records of vanished files moved off a path
        aside_moved = False
        try:
            if aside:
                _verified_move(target_dest, aside[1], occupant_sha)
                aside_moved = True
                for row in followed:
                    row.full_path = str(aside[1])
                gave_up = [_give_up_path(row) for row in stale]
                await db.flush()
            else:
                gave_up = await _free_the_name(db, dest, asset.id)
            sha_before, sha_after = _verified_move(src, dest, sha)
        except Exception as exc:
            unmoved = planned
            if aside and aside_moved:
                try:
                    _verified_move(aside[1], target_dest, occupant_sha)
                    for row in followed:
                        row.full_path = str(target_dest)
                except Exception:
                    # It stays where it is, but never without a record to undo it from.
                    _done(planned[0], str(planned[0].sha256_before), reversible=True)
                    await db.commit()
                    unmoved = [log]
            await _close_unmoved(db, unmoved, str(exc))
            raise

        asset.full_path = str(dest)
        asset.filename = dest.name
        asset.ext = dest.suffix.lower()
        asset.sha256 = sha_after
        await keep_private_after_move(db, asset, str(old_path), str(dest))
        for row in followed if aside_moved else []:
            await keep_private_after_move(db, row, str(target_dest), str(row.full_path))

        if set_aside is not None:  # the two are undone together
            _done(set_aside, str(set_aside.sha256_before), reversible=True)
        _done(log, sha_after, reversible=True)
        log.sha256_before = sha_before
        if gave_up:
            log.details = {**log.details, "gave_up_path": gave_up}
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
        old_path = asset.full_path
        details = {
            "asset_id": str(asset.id),
            "reason": reason,
            "previous_status": asset.status.value,
        }
        sha = _sha_or_refuse(src)
        intent = _intent("QUARANTINE", old_path, dest, sha, details, proposal_id)
        (log,) = await _write_ahead(db, [intent])
        try:
            sha_before, sha_after = _verified_move(src, dest, sha)
        except Exception as exc:
            await _close_unmoved(db, [log], str(exc))
            raise

        asset.full_path = str(dest)
        asset.status = AssetStatus.QUARANTINED
        asset.quarantined_at = datetime.now(UTC)
        asset.sha256 = sha_after
        await keep_private_after_move(db, asset, str(old_path), str(dest))

        _done(log, sha_after, reversible=True)
        log.sha256_before = sha_before
        await db.commit()
        await db.refresh(log)
        return log

    @staticmethod
    async def rollback_audit_log(
        db: AsyncSession,
        audit_id: uuid.UUID,
        *,
        accept_sha256: Collection[str] = (),
        accept_path: str | None = None,
    ) -> AuditLog:
        """Undo a move or quarantine exactly, or refuse and say why.

        The file goes back under its old name, never another one, with the status it had. A move
        that set another file aside is undone together with that file, the moved one first.

        A file changed since the move is refused (`ChangedSinceMove`) unless the hash it has now
        is in `accept_sha256`: then the current version goes back, and the entry says so.

        A file moved again outside the app is refused (`MovedOutside`) with the place it is at,
        and goes back from there when `accept_path` is that place.
        """
        asked = await db.get(AuditLog, audit_id)
        if not asked:
            raise SafeExecutionError("Audit log entry not found.")
        move_id, aside_id = _paired(asked)
        move = await _locked(db, move_id)
        aside = await _locked(db, aside_id) if aside_id else None
        entry = aside if aside_id == audit_id else move
        if entry is None or not entry.reversible or entry.reverted_at is not None:
            raise SafeExecutionError("Audit entry is not reversible or has already been reverted.")

        # The other half of a pair counts only if it happened.
        todo = [e for e in (move, aside) if e and e.reversible and e.reverted_at is None]
        accepted = set(accept_sha256)
        vacated: Path | None = None
        steps: list[tuple[AuditLog, bool, str, Path]] = []
        # The entries stay as written; a folder may have changed place since.
        places = {
            item.id: (
                await present_place(db, str(item.source_path), getattr(item, "created_at", None)),
                await present_place(db, str(item.dest_path), getattr(item, "created_at", None)),
            )
            for item in todo
        }
        for item in todo:  # everything is checked before anything moves
            refill = set()
            if aside and item is move:
                refill = accepted | {aside.sha256_after or ""}
            back, sha, now = await _check_undo(
                db,
                item,
                vacated=vacated,
                refill=refill,
                accepted=accepted,
                accept_path=accept_path,
                places=places[item.id],
            )
            steps.append((item, back, sha, now))
            vacated = None if back else now

        moving = [(item, sha, now) for item, back, sha, now in steps if not back]
        intents = [
            _intent(
                "ROLLBACK",
                str(now),
                places[item.id][0],
                sha,
                {
                    "reverted_audit_id": str(item.id),
                    "asset_id": (item.details or {}).get("asset_id"),
                },
                item.proposal_id,
            )
            for item, sha, now in moving
        ]
        written = await _write_ahead(db, intents) if intents else []
        planned = {item.id: row for (item, _, _), row in zip(moving, written, strict=True)}

        undone: dict[uuid.UUID, AuditLog] = {}
        try:
            for item, already_back, sha, now in steps:
                undone[item.id] = await _put_back(
                    db,
                    item,
                    sha=sha,
                    already_back=already_back,
                    now=now,
                    planned=planned.get(item.id),
                    old=Path(places[item.id][0]),
                )
        except Exception as exc:
            if undone and isinstance(exc, SafeExecutionError):
                await db.commit()  # what did move back is recorded
            unmoved = [row for key, row in planned.items() if key not in undone]
            await _close_unmoved(db, unmoved, str(exc))
            raise
        await db.commit()
        await db.refresh(undone[audit_id])
        return undone[audit_id]


async def write_down(
    db: AsyncSession,
    kind: str,
    source: Path | str,
    dest: Path | str,
    sha: str | None,
    details: dict[str, Any],
) -> AuditLog:
    """Commit what the vault or the cloud offload is about to move or write, before it does."""
    (row,) = await _write_ahead(db, [_intent(kind, source, dest, sha, details, None)])
    return row


async def restate(
    db: AsyncSession,
    row: AuditLog,
    kind: str,
    dest: Path | str,
    sha: str,
    details: dict[str, Any],
) -> None:
    """The same entry, now about the next step. Commits, before that step."""
    row.action_type = f"{kind}{PENDING}"
    row.dest_path = str(dest)
    row.sha256_before = sha
    row.details = details
    await db.commit()


def record_unseal(row: AuditLog, item: VaultItem | None, restored: Path | str, sha: str) -> None:
    """The readable copy is written: the entry says where, and the vault no longer says sealed."""
    row.dest_path = str(restored)
    _done(row, sha, reversible=False)
    if item is not None:
        item.status = VaultItemStatus.RESTORED
        item.last_decrypted_at = datetime.now(UTC)


def _clear_temp(row: AuditLog, temp: Path) -> None:
    """Remove the app's own unfinished copy that a cut left: never a tracked file, never a folder.

    Raises while it cannot be reached or removed, so the entry stays pending."""
    if not Path(temp.anchor).exists():
        raise SafeExecutionError(f"The drive of {temp} is not connected.")
    path = openable_path(temp)
    if path.is_file():
        path.unlink()
        removed = [*row.details.get("temp_removed", []), str(temp)]
        row.details = {**row.details, "temp_removed": removed}


async def close_unmoved(db: AsyncSession, row: AuditLog, why: str) -> None:
    """The move failed: close the entry if the file is still where it was."""
    await _close_unmoved(db, [row], why)


async def record_seal(db: AsyncSession, row: AuditLog, *, intact: bool = True) -> VaultItem:
    """The original is set aside: the sealed file joins the vault. Does not commit.

    `intact` is False when the sealed copy is no longer what was checked: it is then listed as
    damaged and never counted as verified.
    """
    details = row.details
    asset = await db.get(Asset, uuid.UUID(details["asset_id"]))
    item = VaultItem(
        id=uuid.UUID(details["vault_item_id"]),
        asset_id=asset.id if asset else None,
        original_path=row.source_path,
        vault_path=row.dest_path,
        quarantined_original_path=details["quarantined_original_path"],
        original_filename=details["original_filename"],
        original_size_bytes=details["original_size_bytes"],
        encrypted_size_bytes=details["encrypted_size_bytes"],
        plaintext_sha256=row.sha256_before,
        ciphertext_sha256=details["ciphertext_sha256"],
        backend=VaultBackend(details["backend"]),
        status=VaultItemStatus.SEALED if intact else VaultItemStatus.ERROR,
        crypto_metadata=details["crypto_metadata"],
        sealed_at=datetime.now(UTC),
        last_verified_at=datetime.now(UTC) if intact else None,
    )
    db.add(item)
    if asset:
        asset.status = AssetStatus.ARCHIVED  # the original now lives in quarantine
        asset.status_before_missing = None  # a scan may have missed it meanwhile
        asset.missing_since = None
        if intact:  # otherwise the app's text may help to recognise what was damaged
            await forget_content(db, asset)
    if not intact:
        row.details = {**row.details, "sealed_copy": "damaged or missing"}
    _done(row, details["ciphertext_sha256"], reversible=False)
    return item


async def record_offload(db: AsyncSession, row: AuditLog) -> None:
    """The local copy of a file kept in the cloud is set aside. Does not commit."""
    details = row.details
    source, dest = str(row.source_path), str(row.dest_path)
    rec = await db.get(CloudReconciliationRecord, uuid.UUID(details["record_id"]))
    if rec:
        rec.state = CloudSyncState.LOCAL_OFFLOADED
        rec.safe_to_offload = False
        rec.offloaded_quarantine_path = dest
        rec.reason = "Verified against cloud checksum and safely moved to quarantine."
        rec.reconciled_at = datetime.now(UTC)
    asset = await db.get(Asset, uuid.UUID(details["asset_id"]))
    if asset and asset.full_path in (source, dest):  # seen elsewhere since: that is newer
        asset.full_path = dest
        asset.status = AssetStatus.QUARANTINED
        asset.quarantined_at = datetime.now(UTC)
        asset.sha256 = row.sha256_before
        asset.status_before_missing = None
        await keep_private_after_move(db, asset, source, dest)
        asset.missing_since = None
    _done(row, str(row.sha256_before), reversible=True)


def record_replaced(db: AsyncSession, row: AuditLog, restored_sha256: str | None) -> None:
    """The file a vault restore replaced is set aside; the entry says where.

    When the restored file took its place, that is written down too, as the other half of a
    pair: an undo puts the restored file back beside it and the replaced one where it was.
    """
    _done(row, str(row.sha256_before), reversible=False)
    target = Path(str(row.source_path))
    restored = row.details.get("restored_path")
    if not _exists(target):  # the restore stopped half way: the old file can simply go back
        row.reversible = True
        return
    if not restored or not restored_sha256 or not _is_the_file(target, restored_sha256):
        return
    placed = AuditLog(
        id=uuid.uuid4(),
        action_type="VAULT_RESTORE_PLACE",
        source_path=restored,
        dest_path=str(target),
        sha256_before=restored_sha256,
        sha256_after=restored_sha256,
        details={
            "vault_item_id": row.details.get("vault_item_id"),
            "displaced_audit_id": str(row.id),
        },
        reversible=True,
    )
    row.reversible = True
    row.details = {**row.details, "pair_audit_id": str(placed.id)}
    db.add(placed)


async def settle_pending_moves(db: AsyncSession) -> int:
    """At start: finish or close each entry left pending, by where the file with its hash is.

    Returns how many stay pending, because the file is in neither place (a drive that is not
    connected, say). They are looked at again at the next start. No file is moved.
    """
    rows = (
        await db.scalars(
            select(AuditLog)
            .where(AuditLog.action_type.in_(PENDING_ACTIONS))
            .order_by(AuditLog.created_at)
        )
    ).all()
    # The two halves of a pair often carry the same time, so their order is set here.
    ids = [r.id for r in sorted(rows, key=_goes_second)]
    left = 0
    for row_id in ids:
        try:
            row = await db.get(AuditLog, row_id)
            if row is None or row.action_type not in PENDING_ACTIONS:
                continue
            settled = await _settle(db, row)
            await db.commit()
        except Exception:
            logger.warning("Could not settle pending entry %s", row_id, exc_info=True)
            await db.rollback()
            settled = False
        left += not settled
    await _settle_claimed(db)
    return left


async def _settle_claimed(db: AsyncSession) -> None:
    """Moves and links that were taken for an answer and never finished."""
    ids = (
        await db.scalars(
            select(ActionProposal.id).where(
                ActionProposal.status == ProposalStatus.APPROVED,
                ActionProposal.action_type.in_(ONE_ANSWER),
            )
        )
    ).all()
    for proposal_id in ids:
        try:
            await settle_claim(db, proposal_id)
        except Exception:
            logger.warning("Could not settle approval %s", proposal_id, exc_info=True)
            await db.rollback()


async def settle_claim(db: AsyncSession, proposal_id: uuid.UUID) -> None:
    """One approved move or link that did not finish: finish it if its file moved, leave it while
    its entry is pending, and otherwise ask again, since nothing happened."""
    proposal = await db.get(ActionProposal, proposal_id, with_for_update=True)
    if proposal is None or proposal.status != ProposalStatus.APPROVED:
        return
    entries = (
        await db.scalars(
            select(AuditLog).where(
                AuditLog.proposal_id == proposal.id,
                AuditLog.action_type.in_(["MOVE", f"MOVE{PENDING}"]),
            )
        )
    ).all()
    if any(e.action_type == f"MOVE{PENDING}" for e in entries):
        await db.commit()
        return
    moved = next((e for e in entries if e.reverted_at is None), None)
    if moved is not None:
        record = await db.get(Asset, proposal.asset_id)
        await _finish_the_proposal(db, proposal, record)
    else:
        newer = await db.scalar(
            select(ActionProposal.id)
            .where(
                ActionProposal.asset_id == proposal.asset_id,
                ActionProposal.status == ProposalStatus.PROPOSED,
            )
            .limit(1)
        )
        # One open proposal per file: a newer one replaces this.
        proposal.status = ProposalStatus.EXPIRED if newer else ProposalStatus.PROPOSED
        proposal.decided_at = datetime.now(UTC) if newer else None
    await db.commit()


def _goes_second(row: AuditLog) -> bool:
    """True for the half of a pair whose record takes a name that the other half's record leaves.

    For a move that is the moved file, after the file set aside. For an undo it is the file set
    aside, after the moved one (which alone has an `asset_id`).
    """
    if row.action_type == f"ROLLBACK{PENDING}":
        return not row.details.get("asset_id")
    return "trigger_asset_id" not in row.details


async def _settle(db: AsyncSession, row: AuditLog) -> bool:
    kind = row.action_type.removesuffix(PENDING)
    source = Path(str(row.source_path))
    if kind in ("VAULT_SEAL_COPY", "VAULT_UNSEAL"):
        _clear_temp(row, Path(row.details["temp_path"]))
        wanted = row.details.get("plaintext_sha256")
        if kind == "VAULT_UNSEAL" and _is_the_file(Path(str(row.dest_path)), wanted):
            item = await db.get(VaultItem, uuid.UUID(row.details["vault_item_id"]))
            record_unseal(row, item, str(row.dest_path), str(wanted))
        else:
            _mark_not_done(row, "It was cut off before it finished.")
        return True
    # A sealing's `dest_path` names the sealed copy; the original goes into quarantine.
    dest = Path(str(row.details.get("quarantined_original_path") or row.dest_path))
    at_source = _is_the_file(source, row.sha256_before)
    at_dest = _is_the_file(dest, row.sha256_before)
    # A half-copied file goes only while a whole one is there.
    if at_source or at_dest:
        _clear_temp(row, move_temp(source, dest))
    if restored := row.details.get("restored_path"):  # the second move of a restore over a file
        item = await db.get(VaultItem, uuid.UUID(row.details["vault_item_id"]))
        whole = item.plaintext_sha256 if item else None
        if _is_the_file(Path(restored), whole) or _is_the_file(source, whole):
            _clear_temp(row, move_temp(Path(restored), source))
    original = None
    if row.action_type == f"ROLLBACK{PENDING}":
        original = await db.get(AuditLog, uuid.UUID(row.details["reverted_audit_id"]))
        if original is None or original.reverted_at is not None:
            _mark_not_done(row, "A later undo finished it.")
            return True

    # A restore puts another file where the replaced one was, which may hold the same bytes.
    if at_dest and (not at_source or kind == "VAULT_REPLACE"):
        if kind == "VAULT_SEAL":
            intact = _is_the_file(Path(str(row.dest_path)), row.details["ciphertext_sha256"])
            await record_seal(db, row, intact=intact)
            return True
        if kind == "CLOUD_SAFE_OFFLOAD":
            await record_offload(db, row)
            return True
        if kind == "VAULT_REPLACE":
            item = await db.get(VaultItem, uuid.UUID(row.details["vault_item_id"]))
            record_replaced(db, row, item.plaintext_sha256 if item else None)
            return True
        if original is None:
            return await _record_the_move(db, row, source, dest)
        record_id = original.details.get("asset_id") or original.details.get("displaced_asset_id")
        record = await db.get(Asset, uuid.UUID(record_id)) if record_id else None
        if record and Path(record.full_path) not in (source, dest):
            # Seen somewhere else since: that is newer. The file did go back, so the entry
            # is closed and the record is left alone.
            original.reverted_at = datetime.now(UTC)
            _done(row, str(row.sha256_before), reversible=False)
            return True
        sha = str(row.sha256_before)
        now = Path(str(row.source_path))
        await _put_back(
            db,
            original,
            sha=sha,
            already_back=True,
            now=now,
            planned=row,
            old=Path(str(row.dest_path)),
        )
        return True
    # A file in both places (a copy to another drive, cut short) counts as not moved: the
    # record stays on the original and neither is touched.
    if at_source or (_exists(source) and not _exists(dest)):
        _mark_not_done(row, f"A copy is also at {dest}." if at_dest else "The file did not move.")
        return True
    logger.warning("Pending entry %s: the file is at neither %s nor %s", row.id, source, dest)
    return False


async def _record_the_move(db: AsyncSession, row: AuditLog, source: Path, dest: Path) -> bool:
    """What `move_asset` and `quarantine_asset` record after a move, for one that was cut off."""
    details = row.details
    set_aside = "trigger_asset_id" in details
    record_id = details.get("displaced_asset_id" if set_aside else "asset_id")
    record = await db.get(Asset, uuid.UUID(record_id)) if record_id else None
    _done(row, str(row.sha256_before), reversible=True)
    if record and Path(record.full_path) not in (source, dest):
        return True  # seen somewhere else since: that is newer
    if record:
        gave_up = await _free_the_name(db, dest, record.id, there_already=True)
        if gave_up:
            row.details = {**row.details, "gave_up_path": gave_up}
        record.full_path = str(dest)
        record.filename = dest.name
        record.ext = dest.suffix.lower()
        record.sha256 = row.sha256_before
        await keep_private_after_move(db, record, str(source), str(dest))
        if set_aside:
            return True
        if row.action_type == "QUARANTINE":
            record.status = AssetStatus.QUARANTINED
            record.quarantined_at = datetime.now(UTC)
        elif record.status == AssetStatus.MISSING:
            previous = details.get("previous_status")
            record.status = AssetStatus(previous) if previous else AssetStatus.INDEXED
        record.missing_since = None

    proposal = await db.get(ActionProposal, row.proposal_id) if row.proposal_id else None
    # An approval already taken is finished by `settle_claim`, which runs after the entries.
    if set_aside or proposal is None or proposal.status != ProposalStatus.PROPOSED:
        return True
    await _finish_the_proposal(db, proposal, record)
    return True


async def _finish_the_proposal(
    db: AsyncSession, proposal: ActionProposal, record: Asset | None
) -> None:
    """What an approval records after its move, for one that was cut off before it could."""
    proposal.status = ProposalStatus.EXECUTED
    proposal.decided_at = datetime.now(UTC)
    if record and await make_the_link(db, record, proposal.payload):
        await suggestions.answered(db, proposal, suggestions.APPROVED)
        if record.status == AssetStatus.INBOX:
            record.status = AssetStatus.LINKED
