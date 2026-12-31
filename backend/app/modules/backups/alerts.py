"""Notices for backups that did not happen, and the warning when nothing is verified."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_system import BackupJobKind, BackupSchedule
from app.modules.backups.drill_schedule import is_stuck, load_state
from app.modules.backups.verified import backup_verdicts, loaded_here_at
from app.services.incidents import record_incident

NOT_DONE = "BACKUP_NOT_DONE"
WARN_AFTER = timedelta(days=7)
# The weekly check runs an hour after the night's backup, so exactly seven days would warn for
# that hour every week.
GRACE = timedelta(hours=6)
COPYING = (BackupJobKind.FULL_BACKUP, BackupJobKind.RESTIC_SNAPSHOT)


def _what_happened(status: str) -> str:
    if status.startswith("missed"):
        return "was missed"
    if status in ("partial", "incomplete"):
        return "did not copy everything"
    return "did not work"


async def note_outcome(db: AsyncSession, schedule: BackupSchedule, status: str) -> None:
    """One notice while a scheduled backup is not working; a good run closes it."""
    if schedule.kind not in COPYING:
        return
    open_notices = [
        row
        for row in await db.scalars(
            select(SystemIncident).where(
                SystemIncident.error_code == NOT_DONE, SystemIncident.resolved_at.is_(None)
            )
        )
        if (row.context or {}).get("schedule") == schedule.name
    ]
    if status == "ok":
        for row in open_notices:
            row.resolved_at = datetime.now(UTC)
        await db.commit()
        return
    if open_notices:
        return
    await record_incident(
        service="backup",
        severity=IncidentSeverity.WARNING,
        error_code=NOT_DONE,
        message=f"The backup '{schedule.name}' {_what_happened(status)}. See the Backups page.",
        context={"schedule": schedule.name},
        db=db,
    )


async def backup_health(db: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    """Whether to warn: damage was found, or folders are watched and no backup was verified for
    seven days."""
    now = now or datetime.now(UTC)
    watched_since = await db.scalar(select(func.min(WatchedRoot.created_at)))
    verified, damaged = await backup_verdicts(db)
    loaded = await loaded_here_at(db)
    since = verified["at"] if verified else watched_since
    if since is not None and loaded is not None:
        since = max(since, loaded)
    return {
        "overdue": watched_since is not None
        and now - max(since, watched_since) > WARN_AFTER + GRACE,
        "damaged": damaged,
        # A restore test that has not been possible for four weeks counts like an unverified backup.
        "drill_stuck": is_stuck(await load_state(db), now),
        "last_verified_at": verified["at"].isoformat() if verified else None,
    }
