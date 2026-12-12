"""Backups & Restore: editable backup schedules, snapshot history and restore drills."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AuditLog, Project, ProjectStatus
from app.db.models_system import BackupCadence, BackupJobKind, BackupSchedule
from app.services.backup_runner import (
    build_restic_env,
    run_full_backup_cycle,
    run_restic_backup,
    run_restic_check,
)
from app.services.event_bus import publish_event
from app.services.hashing import compute_sha256
from app.services.local_runtime import pg_restore_list_command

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


async def _active_project_folders(db: AsyncSession) -> list[str]:
    projects = (
        await db.scalars(select(Project).where(Project.status == ProjectStatus.ACTIVE))
    ).all()
    return [p.canonical_folder for p in projects if p.canonical_folder]


async def run_backup_kind(db: AsyncSession, kind: BackupJobKind) -> dict[str, Any]:
    """Execute one backup task and record it in the audit log (snapshot history)."""
    if kind == BackupJobKind.FULL_BACKUP:
        if not settings.backup_target_dir:
            return {"status": "skipped", "reason": "BACKUP_TARGET_DIR is not set."}
        return await run_full_backup_cycle(db)  # writes its own BACKUP_SNAPSHOT audit row

    if kind == BackupJobKind.RESTIC_SNAPSHOT:
        result = await asyncio.to_thread(run_restic_backup, await _active_project_folders(db))
        action = "RESTIC_SNAPSHOT"
    else:
        result = await asyncio.to_thread(run_restic_check, read_data_subset="5%")
        action = "RESTIC_CHECK"
    if result.get("status") in ("ok", "failed") and result.get("available", True):
        db.add(
            AuditLog(
                action_type=action,
                source_path=result.get("repository"),
                dest_path=result.get("repository"),
                details=result,
                reversible=False,
            )
        )
        await db.commit()
    return result


async def run_due_schedules(db: AsyncSession, now: datetime | None = None) -> list[dict[str, Any]]:
    """Run every enabled schedule whose slot has passed since its last run."""
    now = now or datetime.now(UTC)
    ran: list[dict[str, Any]] = []
    for sched in (await db.scalars(select(BackupSchedule).order_by(BackupSchedule.name))).all():
        if not is_due(sched, now):
            continue
        sched.last_run_at = now  # claim the slot first so a crash never loops on it
        await db.commit()
        try:
            result = await run_backup_kind(db, sched.kind)
            status = str(result.get("status", "ok"))
        except Exception as exc:
            result, status = {"status": "failed", "error": str(exc)[:300]}, "failed"
        sched.last_status = status
        await db.commit()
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


def _pg_restore_list(dump_path: Path) -> tuple[bool, str]:
    """Ask pg_restore to read the archive's table of contents."""
    cmd = pg_restore_list_command("solid_engine_db")
    if cmd is None:
        return False, "Neither a local pg_restore nor Docker is available."
    with dump_path.open("rb") as fh:
        proc = subprocess.run(
            cmd,
            check=False,
            stdin=fh,
            capture_output=True,
            timeout=300,
        )
    if proc.returncode != 0:
        return False, (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
    entries = sum(
        1
        for line in proc.stdout.decode("utf-8", "replace").splitlines()
        if line and line[0].isdigit()
    )
    return True, f"Archive readable: {entries} restore entries."


def _restic_restore_dry_run(snapshot_id: str | None) -> tuple[bool, str]:
    if shutil.which("restic") is None or not settings.restic_repository:
        return False, "restic is not installed or RESTIC_REPOSITORY is not set."
    with tempfile.TemporaryDirectory(prefix="solid_restore_drill_") as tmp:
        proc = subprocess.run(
            [
                "restic",
                "-r",
                settings.restic_repository,
                "restore",
                snapshot_id or "latest",
                "--target",
                tmp,
                "--dry-run",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=900,
            env=build_restic_env(),
        )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:300]
    return True, (proc.stdout.strip().splitlines() or ["Dry-run restore succeeded."])[-1][:300]


async def run_restore_drill(db: AsyncSession, audit_id: uuid.UUID) -> dict[str, Any]:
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
        if not db_part.get("dump_path") or not dump.exists():
            checks.append(
                {
                    "check": "dump_present",
                    "ok": False,
                    "detail": "Dump file is no longer at its recorded path.",
                }
            )
        else:
            sha = await asyncio.to_thread(compute_sha256, dump)
            checks.append(
                {
                    "check": "sha256",
                    "ok": sha == db_part.get("sha256"),
                    "detail": "Hash matches the recorded value."
                    if sha == db_part.get("sha256")
                    else "Hash differs from the recorded value.",
                }
            )
            ok, msg = await asyncio.to_thread(_pg_restore_list, dump)
            checks.append({"check": "pg_restore_list", "ok": ok, "detail": msg})
    else:
        snap_id = (details.get("summary") or {}).get("snapshot_id")
        ok, msg = await asyncio.to_thread(_restic_restore_dry_run, snap_id)
        checks.append({"check": "restic_dry_run", "ok": ok, "detail": msg})

    passed = all(c["ok"] for c in checks)
    report = {"passed": passed, "checks": checks, "tested_at": datetime.now(UTC).isoformat()}
    details["restore_test"] = report
    log.details = details
    db.add(
        AuditLog(
            action_type="RESTORE_TEST",
            source_path=log.dest_path,
            dest_path=None,
            details={"snapshot_id": str(log.id), **report},
            reversible=False,
        )
    )
    await db.commit()
    return report
