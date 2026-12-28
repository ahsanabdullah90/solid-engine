"""The computer's model status and indexing one file. Always on: neither is search."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models import Asset
from app.db.session import get_db
from app.workers.arq_worker import extract_and_embed_job
from app.workers.gpu_service import gpu_manager

router = APIRouter(prefix="/api", tags=["gpu-and-search"])


@router.get("/gpu/status")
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


@router.post(
    "/assets/{asset_id}/index",
    response_model=AssetIndexResult,
    response_model_exclude_unset=True,
)
async def index_single_asset(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Run on-demand extraction, active-model embedding, and near-duplicate detection."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    return await extract_and_embed_job({}, str(asset_id))
