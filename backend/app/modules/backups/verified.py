"""The newest backup that was checked afterwards, read from what the runs recorded.

Verified means one of three things: a plain copy that was compared with the originals, a restic
snapshot that a later `restic check` covered, or a restore drill that read files back and passed.
The quick restore test by hand proves the database copy only. `at` is always when the backup was
made, not when it was checked: a weekly check of an old snapshot makes nothing new.

A check or restore test that found damage (`"damaged": True` in its record) withdraws every backup
at that place made up to then. Damage a drill or a check found takes a later drill, or a check
that read all the data, that passes there. The quick test reads only a database copy, so it
answers only for damage a quick test itself found. A check or test that could not be done (place
not reachable, locked, wrong key, app closing) says nothing either way.

Only what happened after this database was last loaded on a new computer counts.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog

PLAIN_COPY_TOOLS = ("robocopy", "rsync")
BACKUP_ACTIONS = ("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT")
# What restic 0.16 and later print when `check` finds the repository broken.
DAMAGE_MARKS = ("repository contains errors", "repository is damaged")
# With any of these, the "errors" may only be that the place could not be read.
UNREACHABLE_MARKS = (
    "connection reset",
    "connection refused",
    "i/o timeout",
    "no such host",
    "network is unreachable",
    "tls handshake",
    "context deadline exceeded",
    "input/output error",
    "the device is not ready",
    "the network path was not found",
)


def finds_damage(output: str) -> bool:
    """Whether the output of a failed `restic check` says the backup itself is damaged."""
    text = output.lower()
    return any(m in text for m in DAMAGE_MARKS) and not any(m in text for m in UNREACHABLE_MARKS)


async def loaded_here_at(db: AsyncSession) -> datetime | None:
    """When the database was last loaded on a new computer; earlier runs were the other PC's."""
    return await db.scalar(
        select(func.max(AuditLog.created_at)).where(
            AuditLog.action_type == "LOADED_ON_NEW_COMPUTER"
        )
    )


def _restic_part(row: AuditLog) -> dict[str, Any]:
    details = row.details or {}
    return details if row.action_type == "RESTIC_SNAPSHOT" else details.get("restic") or {}


def _place(row: AuditLog) -> str | None:
    return _restic_part(row).get("repository") or row.dest_path


def _whole(row: AuditLog) -> bool:
    """A run that copied everything it set out to copy. Paths picked by hand are not a backup."""
    details = row.details or {}
    return details.get("status") == "ok" and not details.get("chosen_paths")


def _all_read(details: dict[str, Any]) -> bool:
    """A `restic check` of every part of the data, not a random share of it."""
    return str(details.get("read_data_subset") or "").strip() == "100%"


def _compared(check: dict[str, Any]) -> bool:
    """No difference found, and not because every file changed before it could be looked at."""
    return check.get("ok") is True and bool(check.get("checked") or not check.get("changed_during"))


def _copy_was_compared(row: AuditLog) -> bool:
    details = row.details or {}
    method = (details.get("method") or {}).get("method")
    folders = (details.get("projects") or {}).values()
    return (
        row.action_type == "BACKUP_SNAPSHOT"
        and method in PLAIN_COPY_TOOLS
        and bool(folders)
        and all(_compared(f.get("verification") or {}) for f in folders)
    )


def _found(row: AuditLog, how: str) -> dict[str, Any]:
    summary = _restic_part(row).get("summary") or {}
    return {
        "at": row.created_at,
        "how": how,
        "snapshot_id": summary.get("snapshot_id"),
        "place": _place(row),
    }


async def _records(db: AsyncSession) -> list[AuditLog]:
    """Backup runs, checks and restore tests made since this database was loaded here."""
    query = select(AuditLog).where(
        AuditLog.action_type.in_((*BACKUP_ACTIONS, "RESTIC_CHECK", "RESTORE_TEST"))
    )
    if since := await loaded_here_at(db):
        query = query.where(AuditLog.created_at > since)
    return list(await db.scalars(query.order_by(AuditLog.created_at)))


def _judge(
    rows: list[AuditLog],
) -> tuple[dict[uuid.UUID, AuditLog], dict[str, datetime], set[uuid.UUID], dict[str, datetime]]:
    """(backups, newest passing check per repository, backups tested, damaged places)."""
    backups = {row.id: row for row in rows if row.action_type in BACKUP_ACTIONS}
    checked: dict[str, datetime] = {}  # restic repository -> its newest passing check
    tested: set[uuid.UUID] = set()  # backups a restore test passed on
    damaged: dict[str, datetime] = {}  # place -> newest damage not followed by a pass there
    in_files: set[str] = set()  # damage a drill or a check found: a quick test reads no files
    for row in rows:  # oldest first
        details = row.details or {}
        clears = False  # whether this answers damage found earlier at its place
        if row.action_type == "RESTIC_CHECK":
            place, passed = details.get("repository"), details.get("status") == "ok"
            if passed and place:
                checked[place] = row.created_at
                clears = _all_read(details)
        elif row.action_type == "RESTORE_TEST":
            tested_id = details.get("snapshot_id")
            backup = backups.get(uuid.UUID(tested_id)) if tested_id else None
            # A drill that names no backup says in `source_path` which place it looked at.
            place = _place(backup) if backup else row.source_path
            passed = bool(details.get("passed"))
            drill = details.get("kind") == "drill"  # reads files back
            if passed and drill and backup:
                tested.add(backup.id)
            database_copy_only = backup is not None and not _restic_part(backup).get("repository")
            clears = passed and (drill or (database_copy_only and (place or "") not in in_files))
        else:
            continue
        if not place:
            continue
        if clears:
            damaged.pop(place, None)
            in_files.discard(place)
        elif not passed and details.get("damaged"):
            damaged[place] = row.created_at
            if row.action_type == "RESTIC_CHECK" or details.get("kind") == "drill":
                in_files.add(place)
    return backups, checked, tested, damaged


async def damaged_places(db: AsyncSession) -> set[str]:
    """Places where a check or restore test found damage that nothing has answered."""
    return set(_judge(await _records(db))[3])


async def backup_verdicts(db: AsyncSession) -> tuple[dict[str, Any] | None, bool]:
    """The newest verified backup, and whether damage was found with nothing good made since."""
    backups, checked, tested, damaged = _judge(await _records(db))

    best: dict[str, Any] | None = None
    for row in reversed(list(backups.values())):
        place = _place(row)
        if not _whole(row):
            continue
        if place in damaged and row.created_at <= damaged[place]:
            continue
        repository = _restic_part(row).get("repository")
        if row.id in tested:
            best = _found(row, "drill")
        elif repository in checked and checked[repository] > row.created_at:
            best = _found(row, "restic_check")
        elif _copy_was_compared(row):
            best = _found(row, "copy_checked")
        if best:
            break
    found_damage = any(
        best is None or best["place"] == place or best["at"] <= when
        for place, when in damaged.items()
    )
    return best, found_damage


async def last_verified_copy(db: AsyncSession) -> dict[str, Any] | None:
    """{"at", "how": "copy_checked"|"restic_check"|"drill", "snapshot_id", "place"} or None."""
    return (await backup_verdicts(db))[0]
