"""Workload control: background-work status, schedule, approval mode and "Run now"."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.config import settings
from app.db.session import get_db
from app.paths import STATUS_DIR
from app.services import job_queue
from app.services.workload import (
    RUN_NOW_SECONDS,
    WORKLOAD_STATUS_KEY,
    save_settings,
    workload_status,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/workload", tags=["workload"])


class WorkloadStatus(Answer):
    paused: bool
    schedule: Literal["anytime", "idle", "night"]
    approval_mode: Literal["manual", "auto"]
    run_now_until: str | None
    state: Literal["paused", "up_to_date", "waiting", "working"]
    reason: str | None
    waiting_to_read: int
    listed_only: int
    read: int
    checked_at: str | None
    full_drive: str | None  # reading and sorting are stopped because this drive is full


class WorkloadUpdate(BaseModel):
    schedule: Literal["anytime", "idle", "night"] | None = None
    approval_mode: Literal["manual", "auto"] | None = None


async def _last_check() -> dict[str, Any] | None:
    try:
        client = Redis.from_url(settings.redis_url)
        try:
            raw = await client.get(WORKLOAD_STATUS_KEY)
        finally:
            await client.aclose()
        return json.loads(raw) if raw else None
    except Exception:
        return None


def _full_drive() -> str | None:
    """What the supervisor wrote when a full drive made it stop the worker and the watcher."""
    try:
        note = json.loads((STATUS_DIR / "full_drive.json").read_text(encoding="utf-8"))
        return str(note["drive"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def _queued_sorts() -> int:
    pool = await job_queue.connect()
    try:
        return len(await job_queue.waiting_arguments(pool, "classify_asset_job"))
    finally:
        await pool.aclose()


async def _waiting_to_sort() -> int:
    """Files whose sorting is queued or running. 0 when the queue cannot be asked quickly."""
    try:
        return await asyncio.wait_for(_queued_sorts(), 1.0)
    except Exception:
        return 0


async def _status(db: AsyncSession, last: dict[str, Any] | None) -> dict:
    to_sort = await _waiting_to_sort()
    return {**await workload_status(db, last, to_sort), "full_drive": _full_drive()}


@router.get("", response_model=WorkloadStatus)
async def get_workload(db: AsyncSession = Depends(get_db)) -> dict:
    return await _status(db, await _last_check())


@router.patch("", response_model=WorkloadStatus)
async def update_workload(payload: WorkloadUpdate, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await save_settings(db, payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _status(db, await _last_check())


@router.post("/run-now", response_model=WorkloadStatus)
async def run_now(db: AsyncSession = Depends(get_db)) -> dict:
    """Ignore the schedule and the busy check for 30 minutes (a pause still wins)."""
    await save_settings(db, {"run_now_until": time.time() + RUN_NOW_SECONDS})
    try:
        await job_queue.enqueue("read_new_files_job")
        # Files a quick reading took while the PC was busy still owe their sorting.
        await job_queue.enqueue("catch_up_skipped_steps_job")
    except Exception as exc:  # the 2-minute schedule picks it up anyway
        logger.info("Could not queue reading right away: %s", exc)
    return await _status(db, None)
