from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.embeddings import embed
from app.services.hybrid_search import hybrid_search_assets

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
