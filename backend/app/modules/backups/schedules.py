"""Backups & Restore: editable backup schedules, snapshot history and restore drills."""

from __future__ import annotations

import asyncio
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import part_status
from app.config import settings
from app.db.models import AuditLog
from app.db.models_system import BackupCadence, BackupJobKind, BackupSchedule
from app.modules.backups.alerts import note_outcome
from app.modules.backups.runner import (
    BUSY_MESSAGE,
    INCOMPLETE,
    NO_TARGET_MESSAGE,
    BackupBusy,
    backup_run_slot,
    backup_running,
    build_restic_env,
    collect_backup_folders,
    effective_restic_repository,
    failed_step,
    get_install,
    note_missing_folders,
    place_problem,
    repository_is_offsite,
    restic_backup_folders,
    restic_backup_with_record,
    restic_repo_for_target,
    run_full_backup_cycle,
    run_restic_check,
)
from app.modules.backups.verified import finds_damage
from app.services import long_run, restic
from app.services.database_copy import pg_restore_list
from app.services.event_bus import publish_event
from app.services.hashing import compute_sha256
from app.services.local_runtime import (
    RESTORE_CHECK_PREFIX,
    LocalRuntimeError,
    restore_dump_to_check_database,
)
from app.services.storage_places import get_backup_target
from app.services.workload import check_guard, describe_reason

SNAPSHOT_ACTIONS = ("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT", "RESTIC_CHECK", "RESTORE_TEST")

# Same times as the cron jobs these schedules replace (UTC).
DEFAULT_SCHEDULES: list[dict[str, Any]] = [
    {
        "name": "Nightly database + project mirror",
        "kind": BackupJobKind.FULL_BACKUP,
        "cadence": BackupCadence.DAILY,
        "hour": 4,
        "minute": 0,
        "enabled": True,
    },
    {
        "name": "Weekly restic integrity check",
        "kind": BackupJobKind.RESTIC_CHECK,
        "cadence": BackupCadence.WEEKLY,
        "hour": 5,
        "minute": 0,
        "weekday": 6,
        "enabled": True,
    },
    {
        "name": "Daily restic encrypted snapshot",
        "kind": BackupJobKind.RESTIC_SNAPSHOT,
        "cadence": BackupCadence.DAILY,
        "hour": 2,
        "minute": 30,
        "enabled": False,
    },
]


async def seed_default_schedules(db: AsyncSession) -> int:
    """Insert the default schedules once; user edits are never overwritten."""
    existing = set((await db.scalars(select(BackupSchedule.name))).all())
    created = 0
    for spec in DEFAULT_SCHEDULES:
        if spec["name"] not in existing:
            db.add(BackupSchedule(**spec))
            created += 1
    if created:
        await db.commit()
    return created


def latest_slot(
    now: datetime, cadence: BackupCadence, hour: int, minute: int, weekday: int
) -> datetime:
    """Most recent scheduled UTC time at or before `now`."""
    if cadence == BackupCadence.HOURLY:
        slot = now.replace(minute=minute, second=0, microsecond=0)
        return slot if slot <= now else slot - timedelta(hours=1)
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if cadence == BackupCadence.DAILY:
        return slot if slot <= now else slot - timedelta(days=1)
    slot -= timedelta(days=(slot.weekday() - weekday) % 7)
    return slot if slot <= now else slot - timedelta(days=7)


def next_slot(
    now: datetime, cadence: BackupCadence, hour: int, minute: int, weekday: int
) -> datetime:
    step = {BackupCadence.HOURLY: timedelta(hours=1), BackupCadence.DAILY: timedelta(days=1)}.get(
        cadence, timedelta(days=7)
    )
    return latest_slot(now, cadence, hour, minute, weekday) + step


def is_due(schedule: BackupSchedule, now: datetime) -> bool:
    """Due when enabled and it has not run since its latest slot (missed slots run once, not repeatedly)."""
    if not schedule.enabled:
        return False
    slot = latest_slot(now, schedule.cadence, schedule.hour, schedule.minute, schedule.weekday)
    if schedule.last_run_at is None:
        # A brand-new schedule waits for its first slot instead of firing immediately.
        return schedule.created_at is not None and schedule.created_at <= slot
    return schedule.last_run_at < slot


def serialize_schedule(s: BackupSchedule, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    return {
        "id": str(s.id),
        "name": s.name,
        "kind": s.kind.value,
        "cadence": s.cadence.value,
        "hour": s.hour,
        "minute": s.minute,
        "weekday": s.weekday,
        "enabled": s.enabled,
        "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None,
        "last_status": s.last_status,
        "next_run_at": next_slot(now, s.cadence, s.hour, s.minute, s.weekday).isoformat()
        if s.enabled
        else None,
    }


async def run_backup_kind(db: AsyncSession, kind: BackupJobKind) -> dict[str, Any]:
    """Execute one backup task and record it in the audit log (snapshot history)."""
    target = await get_backup_target(db)
    if not target and kind == BackupJobKind.FULL_BACKUP:
        return await run_full_backup_cycle(
            db
        )  # database safety copy only, see run_database_safety_copy
    if not target:
        return {"status": "skipped", "reason": NO_TARGET_MESSAGE}
    if kind == BackupJobKind.FULL_BACKUP:
        return await run_full_backup_cycle(db, backup_target=target)  # writes its own audit row

    repo = effective_restic_repository(target, await get_install(db))
    if not repo:
        return {"status": "skipped", "reason": "Versioned backups (restic) are not set up yet."}
    try:
        return await run_restic_step(db, kind, repo)
    except BackupBusy:
        return {"status": "busy", "error": BUSY_MESSAGE}


async def _repository_problem(db: AsyncSession, repository: str | None) -> str | None:
    """Why no snapshot may be written into the backup place's repository now; None when it may."""
    target = await get_backup_target(db)
    if not target or settings.restic_repository:
        return None
    install = await get_install(db)
    if repository != restic_repo_for_target(target, install):
        return None
    return await place_problem(db, target, install)


async def run_restic_step(
    db: AsyncSession,
    kind: BackupJobKind,
    repository: str | None,
    *,
    paths: list[str] | None = None,
    tags: list[str] | None = None,
    read_data_subset: str = "5%",
) -> dict[str, Any]:
    """One restic snapshot or check, by hand or on schedule, recorded whether it worked or not.

    Raises BackupBusy when another backup is running.
    """
    try:
        async with backup_run_slot():
            if kind == BackupJobKind.RESTIC_CHECK:
                result = await asyncio.to_thread(
                    run_restic_check, repository=repository, read_data_subset=read_data_subset
                )
            elif why := await _repository_problem(db, repository):
                result = {"status": "failed", "error": why, "repository": repository}
            elif paths:
                chosen: list[str | Path] = [*paths]
                result = await restic_backup_with_record(chosen, repository=repository, tags=tags)
                result["chosen_paths"] = True  # never counts as the last verified backup
            else:  # the usual folders, leaving out skipped and list-only subfolders
                folders = await collect_backup_folders(db)
                await db.commit()  # no database connection is held while restic runs
                result = note_missing_folders(await restic_backup_folders(folders, repository))
    except (OSError, subprocess.SubprocessError) as exc:  # timed out: record it as failed
        result = {**failed_step(exc), "repository": repository}
    finished = result.get("status") in ("ok", "partial", INCOMPLETE, "failed")
    ran = finished and result.get("available", True)
    if repository and ran:
        db.add(
            AuditLog(
                action_type=kind.value,
                source_path=",".join(result.get("paths") or []) or result.get("repository"),
                dest_path=result.get("repository"),
                details=result,
                reversible=False,
            )
        )
        await db.commit()
    return result


MAX_DEFER = timedelta(hours=3)
HASH_DIFFERS = "Hash differs from the recorded value."
RUNNING = "running"  # a schedule whose run began and has not ended


def slot_decision(now: datetime, slot: datetime, guard_reason: str | None) -> str:
    """'run' now, 'defer' to the next 5-minute tick, or 'miss' once 3 hours have passed."""
    if guard_reason is None:
        return "run"
    return "miss" if now - slot > MAX_DEFER else "defer"


async def run_due_schedules(db: AsyncSession, now: datetime | None = None) -> list[dict[str, Any]]:
    """Run every enabled schedule whose slot has passed since its last run.

    Respects "Pause everything" and the workload guard: a blocked slot is retried on the next tick
    for up to 3 hours, then recorded as missed. A run in progress makes this tick skip.
    """
    now = now or datetime.now(UTC)
    ran: list[dict[str, Any]] = []
    if await backup_running():
        return ran
    guard_reason: str | None = None
    guard_checked = False
    for sched in (await db.scalars(select(BackupSchedule).order_by(BackupSchedule.name))).all():
        if sched.last_status == RUNNING:
            # No backup runs now, so that one never ended (a power cut, a kill): its slot is
            # not done.
            sched.last_run_at, sched.last_status = None, "cut off"
            await db.commit()
        if not is_due(sched, now):
            continue
        if not guard_checked:
            guard_reason, guard_checked = await check_guard(db), True
        slot = latest_slot(now, sched.cadence, sched.hour, sched.minute, sched.weekday)
        decision = slot_decision(now, slot, guard_reason)
        if decision == "defer":
            ran.append({"schedule": sched.name, "status": "deferred", "reason": guard_reason})
            continue
        if decision == "miss":
            sched.last_run_at = now  # give up on this slot; the next one runs normally
            sched.last_status = f"missed ({guard_reason})"
            await db.commit()
            await note_outcome(db, sched, sched.last_status)
            await publish_event(
                "BACKUP_SNAPSHOT",
                f"Missed: {sched.name}",
                f"Not run for 3 hours: {describe_reason(guard_reason)}",
                severity="warning",
            )
            ran.append({"schedule": sched.name, "status": "missed", "reason": guard_reason})
            continue
        previous_run, previous_status = sched.last_run_at, sched.last_status
        # Claim the slot only now that the run really starts, and say that it has not ended.
        sched.last_run_at, sched.last_status = now, RUNNING
        await db.commit()
        try:
            with part_status.busy("a backup"):  # a stop waits for it, and only for this
                result = await run_backup_kind(db, sched.kind)
            status = str(result.get("status", "ok"))
        except asyncio.CancelledError:
            # The job's own time limit is a fault: the same backup must not begin again five
            # minutes later. The app closing is not one: the slot runs again after the start.
            await db.rollback()
            await db.refresh(sched)
            if long_run.closing():
                sched.last_run_at, sched.last_status = previous_run, previous_status
                await db.commit()
            else:
                sched.last_status = "failed"
                await db.commit()
                await note_outcome(db, sched, "failed")
            raise
        except Exception as exc:
            result, status = {"status": "failed", "error": str(exc)[:300]}, "failed"
        if long_run.closing():  # ended by the app closing: the slot runs again after the start
            sched.last_run_at, sched.last_status = previous_run, previous_status
            await db.commit()
            break
        if status == "busy":  # a backup started by hand is running: try again next tick
            sched.last_run_at, sched.last_status = previous_run, previous_status
            await db.commit()
            ran.append({"schedule": sched.name, "status": "deferred", "reason": "busy"})
            continue
        sched.last_status = status
        await db.commit()
        await note_outcome(db, sched, status)
        await publish_event(
            "BACKUP_SNAPSHOT",
            f"Scheduled: {sched.name}",
            status,
            severity="success" if status == "ok" else "warning",
        )
        ran.append({"schedule": sched.name, "status": status})
    return ran


def serialize_snapshot(log: AuditLog) -> dict[str, Any]:
    details = log.details or {}
    db_part = details.get("database") or {}
    summary = details.get("summary") or {}
    size = db_part.get("size_bytes") or summary.get("total_bytes_processed")
    status = details.get("status") or (
        "ok" if db_part.get("status") == "ok" else db_part.get("status")
    )
    if log.action_type == "RESTORE_TEST":  # its row says passed or not, never a status
        status = "ok" if details.get("passed") else "failed"
    return {
        "id": str(log.id),
        "action_type": log.action_type,
        "created_at": log.created_at.isoformat(),
        "destination": log.dest_path,
        "sha256": log.sha256_after or db_part.get("sha256"),
        "size_bytes": size,
        "status": status or "ok",
        "snapshot_id": summary.get("snapshot_id"),
        "projects": sorted((details.get("projects") or {}).keys()),
        "restore_test": details.get("restore_test"),
    }


async def list_snapshots(db: AsyncSession, limit: int = 30) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(AuditLog)
            .where(AuditLog.action_type.in_(SNAPSHOT_ACTIONS))
            .order_by(AuditLog.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [serialize_snapshot(r) for r in rows]


async def last_backup(db: AsyncSession) -> dict[str, Any] | None:
    """The latest backup, whatever it ended as. Read from all of the history, not its first page."""
    row = await db.scalar(
        select(AuditLog)
        .where(AuditLog.action_type.in_(("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT")))
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    if row is None:
        return None
    latest = {"created_at": row.created_at.isoformat(), "status": serialize_snapshot(row)["status"]}
    details = row.details or {}
    part = details if row.action_type == "RESTIC_SNAPSHOT" else details.get("restic") or {}
    if part.get("status") == INCOMPLETE:  # the owner needs the names to do something about it
        latest["unread_files"] = part.get("unread_files", 0)
        latest["unread_paths"] = part.get("unread_paths", [])
    return latest


async def last_restore_test(db: AsyncSession) -> dict[str, Any] | None:
    row = await db.scalar(
        select(AuditLog)
        .where(AuditLog.action_type == "RESTORE_TEST")
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    if row is None:
        return None
    details = row.details or {}
    tested = details.get("snapshot_id")  # written by run_restore_drill as the row's id
    backup = await db.get(AuditLog, uuid.UUID(tested)) if tested else None
    return {
        "tested_at": details.get("tested_at") or row.created_at.isoformat(),
        "passed": bool(details.get("passed")),
        "backup_created_at": backup.created_at.isoformat() if backup else None,
    }


async def copy_places(db: AsyncSession) -> dict[str, Any]:
    """Where the latest runs really put copies, read from what each run recorded.

    The chosen place may have changed since, and a run to a cloud place sends its files through
    restic, leaving only the database copy on this computer.
    """
    # A run that could not read every file is shown only while there is no other one.
    complete_first = func.coalesce(AuditLog.details["status"].astext, "") == INCOMPLETE
    # A run that copied nothing is no copy at all. The last backup line still says it failed.
    a_copy = func.coalesce(AuditLog.details["status"].astext, "") != "failed"
    local = await db.scalar(
        select(AuditLog)
        .where(AuditLog.action_type == "BACKUP_SNAPSHOT", a_copy)
        .order_by(complete_first, AuditLog.created_at.desc())
        .limit(1)
    )
    # A full backup counts when it used restic or went to a cloud place (only such a run
    # records `plain_dumps_in_cloud`).
    offsite = await db.scalar(
        select(AuditLog)
        .where(
            a_copy,
            or_(
                AuditLog.action_type == "RESTIC_SNAPSHOT",
                and_(
                    AuditLog.action_type == "BACKUP_SNAPSHOT",
                    or_(
                        AuditLog.details.has_key("restic"),
                        AuditLog.details.has_key("plain_dumps_in_cloud"),
                    ),
                ),
            ),
        )
        .order_by(complete_first, AuditLog.created_at.desc())
        .limit(1)
    )
    return {
        "local_copy": _local_copy(local) if local else None,
        "offsite_copy": _offsite_copy(offsite) if offsite else None,
    }


def _local_copy(row: AuditLog) -> dict[str, Any]:
    details = row.details or {}
    restic_part = details.get("restic") or {}
    repo = restic_part.get("repository")
    method = (details.get("method") or {}).get("method")
    cloud_run = "plain_dumps_in_cloud" in details
    in_local_repo = (
        bool(repo)
        and restic_part.get("status") in ("ok", "partial", INCOMPLETE)
        and not repository_is_offsite(str(repo))
    )
    files_here = in_local_repo or method in ("robocopy", "rsync")
    copy = {"created_at": row.created_at.isoformat(), "database_only": not files_here}
    if files_here:
        place = repo if in_local_repo else row.dest_path
        return {**copy, "place": place, "status": serialize_snapshot(row)["status"]}
    return {
        **copy,
        "place": None if cloud_run else row.dest_path,  # None: on this computer
        "status": (details.get("database") or {}).get("status") or "skipped",
    }


def _offsite_copy(row: AuditLog) -> dict[str, Any]:
    details = row.details or {}
    full = row.action_type == "BACKUP_SNAPSHOT"
    restic_part = (details.get("restic") or {}) if full else details
    repo = restic_part.get("repository")
    return {
        "created_at": row.created_at.isoformat(),
        "status": serialize_snapshot(row)["status"],
        "offsite": repository_is_offsite(repo) if repo else "plain_dumps_in_cloud" in details,
        "sent": restic_part.get("status") in ("ok", "partial", INCOMPLETE),
        "with_database": (details.get("database") or {}).get("stored_in") == "restic",
    }


def _restic_restore_dry_run(snapshot_id: str | None, repository: str | None) -> tuple[bool, str]:
    if not restic.available() or not repository:
        return False, "restic is not installed or no restic repository is set up."
    with tempfile.TemporaryDirectory(prefix="solid_restore_drill_") as tmp:
        proc = restic.restore_dry_run(
            repository, snapshot_id or "latest", target=tmp, env=build_restic_env()
        )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:300]
    return True, (
        "restic can list what it would restore. No file contents were read; the weekly restore "
        "drill reads them."
    )


def _hash_check(dump: Path, recorded: str | None) -> tuple[bool, str]:
    sha = compute_sha256(dump)
    if sha is None:
        return False, "The file could not be read."
    if sha != recorded:
        return False, HASH_DIFFERS
    return True, "Hash matches the recorded value."


def _restore_check(dump: Path) -> tuple[bool, str]:
    check_db = f"{RESTORE_CHECK_PREFIX}{uuid.uuid4().hex[:12]}"
    return True, restore_dump_to_check_database(dump, check_db)


async def _run_check(
    checks: list[dict[str, Any]], name: str, check: Callable[..., tuple[bool, str]], *args: Any
) -> bool:
    """Run one check of a restore test. A timeout or a disk error fails the check, so the test
    is recorded as failed. Left to raise, the last passing test would look like the latest."""
    try:
        ok, detail = await asyncio.to_thread(check, *args)
    except LocalRuntimeError as exc:
        ok, detail = False, str(exc)
    except (OSError, subprocess.SubprocessError) as exc:
        ok, detail = False, failed_step(exc)["error"]
    checks.append({"check": name, "ok": ok, "detail": detail})
    return ok


async def run_restore_drill(db: AsyncSession, audit_id: uuid.UUID) -> dict[str, Any]:
    """The test by hand, in the same slot as backups and the weekly drill (both use throwaway
    databases, which the weekly one clears away). Raises BackupBusy."""
    async with backup_run_slot():
        return await _restore_test(db, audit_id)


async def _restore_test(db: AsyncSession, audit_id: uuid.UUID) -> dict[str, Any]:
    """Restore drill without touching live data: re-hash the DB dump and check it is restorable,
    or run a restic dry-run restore into a throwaway temp folder."""
    log = await db.get(AuditLog, audit_id)
    if log is None or log.action_type not in ("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT"):
        raise ValueError("Snapshot not found.")

    details = dict(log.details or {})
    checks: list[dict[str, Any]] = []
    if log.action_type == "BACKUP_SNAPSHOT":
        db_part = details.get("database") or {}
        dump = Path(db_part.get("dump_path") or "")
        try:
            present = bool(db_part.get("dump_path")) and dump.exists()
            why = "Dump file is no longer at its recorded path."
        except OSError as exc:
            present, why = False, failed_step(exc)["error"]
        if not present:
            checks.append({"check": "dump_present", "ok": False, "detail": why})
        else:
            await _run_check(checks, "sha256", _hash_check, dump, db_part.get("sha256"))
            if await _run_check(checks, "pg_restore_list", pg_restore_list, dump):
                await _run_check(checks, "restore_into_check_database", _restore_check, dump)

    if INCOMPLETE in (details.get("status"), (details.get("restic") or {}).get("status")):
        why = details.get("reason") or "Some files could not be read."
        checks.append({"check": "every_file_read", "ok": False, "detail": why})

    snap_id = (details.get("summary") or {}).get("snapshot_id")
    if log.action_type == "RESTIC_SNAPSHOT" or snap_id:
        repo = effective_restic_repository(await get_backup_target(db), await get_install(db))
        await _run_check(checks, "restic_dry_run", _restic_restore_dry_run, snap_id, repo)

    passed = all(c["ok"] for c in checks)
    report = {"passed": passed, "checks": checks, "tested_at": datetime.now(UTC).isoformat()}
    # A database copy that no longer has the content it was made with is damaged. Anything else
    # that fails may only be a place that could not be read.
    damaged = any(
        c["detail"] == HASH_DIFFERS or finds_damage(c["detail"]) for c in checks if not c["ok"]
    )
    details["restore_test"] = report
    log.details = details
    db.add(
        AuditLog(
            action_type="RESTORE_TEST",
            source_path=log.dest_path,
            dest_path=None,
            details={"snapshot_id": str(log.id), "damaged": damaged, **report},
            reversible=False,
        )
    )
    await db.commit()
    return report
