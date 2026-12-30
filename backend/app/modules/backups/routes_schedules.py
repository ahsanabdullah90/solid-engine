"""Backup schedules, the list of snapshots and restore tests."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models_system import BackupCadence, BackupSchedule
from app.db.session import get_db
from app.modules.backups.answers import (
    DrillRun,
    DrillStatus,
    RestoreTestReport,
    RunResult,
    Schedule,
    Snapshot,
)
from app.modules.backups.drill_schedule import drill_status, run_and_note, save_state
from app.modules.backups.runner import BUSY_MESSAGE, BackupBusy, backup_running
from app.modules.backups.schedules import (
    list_snapshots,
    run_backup_kind,
    run_restore_drill,
    seed_default_schedules,
    serialize_schedule,
)

# Listed with the system routes in the API reference.
router = APIRouter(prefix="/api/backup", tags=["system"])


class ScheduleUpdate(BaseModel):
    enabled: bool | None = None
    cadence: BackupCadence | None = None
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    weekday: int | None = Field(default=None, ge=0, le=6)


@router.get("/schedules", response_model=list[Schedule])
async def list_schedules(db: AsyncSession = Depends(get_db)) -> list[dict]:
    await seed_default_schedules(db)
    rows = (await db.scalars(select(BackupSchedule).order_by(BackupSchedule.name))).all()
    return [serialize_schedule(s) for s in rows]


@router.patch("/schedules/{schedule_id}", response_model=Schedule)
async def update_schedule(
    schedule_id: uuid.UUID, payload: ScheduleUpdate, db: AsyncSession = Depends(get_db)
) -> dict:
    sched = await db.get(BackupSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(sched, field, value)
    await db.commit()
    return serialize_schedule(sched)


@router.post(
    "/schedules/{schedule_id}/run", response_model=RunResult, response_model_exclude_unset=True
)
async def run_schedule_now(schedule_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    sched = await db.get(BackupSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    if await backup_running():
        raise HTTPException(status_code=409, detail="A backup is already running.")
    result = await run_backup_kind(db, sched.kind)
    if result.get("status") == "busy":  # the other process started one meanwhile
        raise HTTPException(status_code=409, detail=result.get("error"))
    sched.last_status = str(result.get("status", "ok"))
    await db.commit()
    return result


@router.get("/snapshots", response_model=list[Snapshot])
async def get_snapshots(
    limit: int = Query(default=30, ge=1, le=200), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    return await list_snapshots(db, limit=limit)


@router.post("/snapshots/{audit_id}/restore-test", response_model=RestoreTestReport)
async def restore_test(audit_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await run_restore_drill(db, audit_id)
    except BackupBusy as exc:
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class DrillUpdate(BaseModel):
    enabled: bool


@router.get("/drill", response_model=DrillStatus)
async def get_drill(db: AsyncSession = Depends(get_db)) -> dict:
    return await drill_status(db)


@router.patch("/drill", response_model=DrillStatus)
async def update_drill(payload: DrillUpdate, db: AsyncSession = Depends(get_db)) -> dict:
    changes: dict = {"enabled": payload.enabled}
    if not payload.enabled:
        changes["due_since"] = None  # switched off is not "could not"
    await save_state(db, **changes)
    return await drill_status(db)


@router.post("/drill/run", response_model=DrillRun)
async def run_drill_now(db: AsyncSession = Depends(get_db)) -> dict:
    """The weekly test, now. It still never runs on battery."""
    report = await run_and_note(db)
    waiting = report.get("waiting")
    if waiting == BUSY_MESSAGE:
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE)
    if waiting:
        why = {
            "battery": "It does not run on battery. Plug the computer in and try again.",
            "paused": "Background work is paused. Resume it and try again.",
        }.get(waiting, "The app is closing.")
        return {"passed": None, "message": why}
    message = report.get("could_not") or report.get("reason")
    return {"passed": report.get("passed"), "message": message}
