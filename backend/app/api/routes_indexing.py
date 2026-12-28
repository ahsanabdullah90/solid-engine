"""The computer's model status and indexing one file. Always on: neither is search."""

from __future__ import annotations

import uuid

from arq import Retry
from fastapi import APIRouter, Depends, HTTPException, Request
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import Asset
from app.db.models_incidents import IncidentSeverity
from app.db.session import get_db
from app.services.incidents import record_incident
from app.workers.arq_worker import extract_and_embed_job
from app.workers.gpu_service import gpu_manager

router = APIRouter(prefix="/api", tags=["gpu-and-search"])


class GpuStatus(Answer):
    enabled: bool
    cuda_available: bool
    device_name: str
    vram_used_mb: int
    vram_total_mb: int
    loaded_models: list[str]
    worker_telemetry_fresh: bool


@router.get("/gpu/status", response_model=GpuStatus)
async def get_gpu_status() -> dict:
    """Live local compute/VRAM and loaded-model telemetry merged with ARQ worker status."""
    gpu_manager.maybe_evict_idle()
    return await gpu_manager.get_merged_gpu_status()


class AssetIndexResult(Answer):
    """What happened to the file: indexed, skipped, deferred or failed."""

    status: str
    asset_id: str | None = None
    reason: str | None = None
    error_code: str | None = None
    near_text_group: str | None = None
    near_image_group: str | None = None


async def _not_indexed(request: Request, retry: Retry) -> HTTPException:
    """The worker would try again later. A request cannot, so it says what happened.

    The incident is the one an unhandled error records, so only the answer differs.
    """
    await record_incident(
        service="api",
        severity=IncidentSeverity.ERROR,
        error_code="UNHANDLED_EXCEPTION",
        message=str(retry) or retry.__class__.__name__,
        exc=retry,
        context={"method": request.method, "path": str(request.url.path)},
    )
    cause = retry.__cause__
    if isinstance(cause, (SQLAlchemyError, RedisError, ConnectionError)):
        return HTTPException(
            status_code=503,
            detail="This file was not indexed: the database or the queue did not answer. Try again.",
        )
    lines = str(cause).strip().splitlines()
    reason = lines[0][:200] if lines else type(cause).__name__
    return HTTPException(status_code=422, detail=f"This file could not be indexed: {reason}")


@router.post(
    "/assets/{asset_id}/index",
    response_model=AssetIndexResult,
    response_model_exclude_unset=True,
)
async def index_single_asset(
    asset_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_db)
) -> dict:
    """Run on-demand extraction, active-model embedding, and near-duplicate detection."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    try:
        return await extract_and_embed_job({}, str(asset_id))
    except Retry as retry:
        raise await _not_indexed(request, retry) from retry
