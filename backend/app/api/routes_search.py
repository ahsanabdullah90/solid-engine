from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset
from app.db.session import get_db
from app.services.embeddings import embed
from app.services.near_dedup import hybrid_search_assets
from app.workers.arq_worker import extract_and_embed_job
from app.workers.gpu_service import gpu_manager

router = APIRouter(prefix="/api", tags=["gpu-and-search"])


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    use_semantic: bool = True
    limit: int = Field(default=20, ge=1, le=100)


class SearchHit(BaseModel):
    asset_id: uuid.UUID
    filename: str
    full_path: str
    status: str
    score: float
    preview: str | None


@router.get("/gpu/status")
async def get_gpu_status() -> dict:
    """Live RTX 3070 Ti VRAM and loaded-model telemetry merged with ARQ worker status."""
    gpu_manager.maybe_evict_idle()
    return await gpu_manager.get_merged_gpu_status()


@router.post("/assets/{asset_id}/index")
async def index_single_asset(asset_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    """Run on-demand CPU/GPU extraction, bge-m3 embedding, and near-duplicate detection."""
    asset = await db.get(Asset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found.")
    return await extract_and_embed_job({}, str(asset_id))


@router.post("/search", response_model=list[SearchHit])
async def search_assets(
    payload: SearchRequest, db: AsyncSession = Depends(get_db)
) -> list[SearchHit]:
    """Search by meaning (this computer's search model) and keywords, merged with RRF.

    With no search model installed, keyword search alone.
    """
    model, vectors = (None, [])
    if payload.use_semantic:
        model, vectors = await embed([payload.query], query=True, priority="interactive")
    hits = await hybrid_search_assets(
        db,
        query=payload.query,
        query_embedding=vectors[0] if vectors else None,
        embedding_model=model,
        limit=payload.limit,
    )
    return [
        SearchHit(
            asset_id=asset.id,
            filename=asset.filename,
            full_path=asset.full_path,
            status=asset.status.value,
            score=score,
            preview=(asset.extracted_text_preview or "")[:240] or None,
        )
        for asset, score in hits
    ]
