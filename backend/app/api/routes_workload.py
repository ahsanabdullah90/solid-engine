"""Workload control: background-work status, schedule, approval mode and "Run now"."""

from __future__ import annotations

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


@router.get("", response_model=WorkloadStatus)
async def get_workload(db: AsyncSession = Depends(get_db)) -> dict:
    return await workload_status(db, await _last_check())


@router.patch("", response_model=WorkloadStatus)
async def update_workload(payload: WorkloadUpdate, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await save_settings(db, payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await workload_status(db, await _last_check())


@router.post("/run-now", response_model=WorkloadStatus)
async def run_now(db: AsyncSession = Depends(get_db)) -> dict:
    """Ignore the schedule and the busy check for 30 minutes (a pause still wins)."""
    await save_settings(db, {"run_now_until": time.time() + RUN_NOW_SECONDS})
    try:
        await job_queue.enqueue("read_new_files_job")
    except Exception as exc:  # the 2-minute schedule picks it up anyway
        logger.info("Could not queue reading right away: %s", exc)
    return await workload_status(db, None)
