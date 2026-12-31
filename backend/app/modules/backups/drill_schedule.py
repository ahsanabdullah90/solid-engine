"""When the weekly restore drill runs, and what the Backups page says about it.

A drill that could not be done, or has to wait, records no restore test. So the dates are kept
here, and a test that has not been possible for four weeks is said out loud.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import part_status
from app.db.models import Asset, AuditLog
from app.db.models_system import AppSetting
from app.modules.backups.drill import clear_scratch, has_left_overs, run_drill
from app.modules.backups.runner import BackupBusy, backup_run_slot, backup_running
from app.modules.backups.verified import loaded_here_at
from app.services.event_bus import publish_event
from app.services.workload import check_guard

KEY = "restore_drill"
EVERY = timedelta(days=7)
RETRY = timedelta(hours=6)  # after a try that could not be done
STUCK = timedelta(weeks=4)
BACKUPS = ("BACKUP_SNAPSHOT", "RESTIC_SNAPSHOT")


async def load_state(db: AsyncSession) -> dict[str, Any]:
    """The kept state. What happened before the database was loaded on this computer happened on
    the other one: it is left out, and "due for" counts from the loading."""
    row = await db.get(AppSetting, KEY, populate_existing=True)
    state = {"enabled": True, **(row.value if row else {})}
    loaded = await loaded_here_at(db)
    if loaded is None:
        return state
    tried = _when(state.get("last_try_at"))
    if tried and tried < loaded:
        state.pop("left_over", None)
    for key in ("last_done_at", "last_try_at"):
        value = _when(state.get(key))
        if value and value < loaded:
            del state[key]
    if (could_not := state.get("could_not")) and datetime.fromisoformat(could_not["at"]) < loaded:
        del state["could_not"]
    if (since := _when(state.get("due_since"))) and since < loaded:
        state["due_since"] = loaded.isoformat()
    return state


async def save_state(db: AsyncSession, **changes: Any) -> None:
    row = await db.get(AppSetting, KEY, populate_existing=True)
    if row is None:
        db.add(AppSetting(key=KEY, value=changes))
    else:
        row.value = {**row.value, **changes}
    await db.commit()


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def is_due(state: dict[str, Any], now: datetime) -> bool:
    done, tried = _when(state.get("last_done_at")), _when(state.get("last_try_at"))
    if not state["enabled"] or (done and now - done < EVERY):
        return False
    return tried is None or now - tried >= RETRY


def is_stuck(state: dict[str, Any], now: datetime) -> bool:
    """Due for four weeks without one result, whatever kept it from running."""
    since = _when(state.get("due_since"))
    return bool(state["enabled"] and since and now - since >= STUCK)


async def run_and_note(db: AsyncSession) -> dict[str, Any]:
    """Run the drill now and keep what happened. Used by the weekly run and by "Test now"."""
    report = await run_drill(db)
    if "waiting" in report:
        return report
    now = datetime.now(UTC).isoformat()
    changes: dict[str, Any] = {"last_try_at": now, "left_over": report.get("left_over")}
    if "could_not" in report:
        changes["could_not"] = {"at": now, "why": report["could_not"]}
    else:
        changes |= {"could_not": None, "due_since": None, "last_done_at": now}
    await save_state(db, **changes)
    if not report.get("passed"):
        await publish_event(
            "BACKUP_SNAPSHOT",
            "Restore test",
            report.get("could_not") or report.get("reason") or "failed",
            severity="warning",
        )
    return report


async def run_due_drill(db: AsyncSession, now: datetime | None = None) -> dict[str, Any] | None:
    """The weekly run. None when there is nothing to do; a blocked run is tried again later."""
    now = now or datetime.now(UTC)
    state = await load_state(db)
    if not is_due(state, now):
        await clear_left_over_copies()  # a cut run's slot can outlive the start's clearing
        return None
    query = select(AuditLog.id).where(AuditLog.action_type.in_(BACKUPS))
    if loaded := await loaded_here_at(db):
        query = query.where(AuditLog.created_at > loaded)
    if not await db.scalar(query.limit(1)):
        return None
    if not state.get("due_since"):
        await save_state(db, due_since=now.isoformat())
    if await backup_running() or await check_guard(db):
        return None
    with part_status.busy("a backup"):  # a stop waits for it, as for a backup
        return await run_and_note(db)


async def clear_left_over_copies() -> None:
    """Copies a power cut left behind, unless a backup or drill is running right now."""
    if not await asyncio.to_thread(has_left_overs):
        return  # the slot is not taken for nothing
    try:
        async with backup_run_slot():
            await asyncio.to_thread(clear_scratch)
    except BackupBusy:
        pass


async def _damaged_names(db: AsyncSession, ids: list[str]) -> list[str]:
    if not ids:
        return []
    rows = await db.scalars(
        select(Asset.full_path).where(Asset.id.in_([uuid.UUID(value) for value in ids]))
    )
    return sorted(rows)


async def drill_status(db: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    """For the screen only: it names the damaged files, which no log does."""
    now = now or datetime.now(UTC)
    state = await load_state(db)
    query = select(AuditLog).where(AuditLog.action_type == "RESTORE_TEST")
    if loaded := await loaded_here_at(db):
        query = query.where(AuditLog.created_at > loaded)
    logs = await db.scalars(query.order_by(AuditLog.created_at.desc()))
    result = None
    for log in logs:
        details = log.details or {}
        if details.get("kind") == "drill":
            result = {
                "tested_at": details.get("tested_at") or log.created_at.isoformat(),
                "passed": bool(details.get("passed")),
                "damaged": bool(details.get("damaged")),
                "reason": details.get("reason"),
                "files": details.get("files") or {},
                "damaged_names": await _damaged_names(db, details.get("damaged_assets") or []),
            }
            break
    done = _when(state.get("last_done_at"))
    return {
        "enabled": state["enabled"],
        "next_due_at": (done + EVERY).isoformat() if done else None,
        "waiting_since": state.get("due_since"),
        "could_not": state.get("could_not"),
        "stuck": is_stuck(state, now),
        "left_over": state.get("left_over"),
        "result": result,
    }
