from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.embeddings import embed
from app.services.passage_search import find_files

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
    passage: str | None = Field(description="The best passage; none when only the name matched.")
    page_number: int | None
    heading: str | None
    reasons: list[str] = Field(description='Why it was found: "words", "name", "meaning".')


PASSAGE_CHARS = 600


@router.post("/search", response_model=list[SearchHit])
async def search_assets(
    payload: SearchRequest, db: AsyncSession = Depends(get_db)
) -> list[SearchHit]:
    """Search the passages of the files by words, file name and meaning (this computer only).

    With no search model installed, words and names alone.
    """
    model, vectors = (None, [])
    if payload.use_semantic:
        model, vectors = await embed([payload.query], query=True, priority="interactive")
    hits = await find_files(
        db,
        payload.query,
        vector=vectors[0] if vectors else None,
        model=model,
        limit=payload.limit,
    )
    return [
        SearchHit(
            asset_id=hit.asset.id,
            filename=hit.asset.filename,
            full_path=hit.asset.full_path,
            status=hit.asset.status.value,
            score=hit.score,
            preview=(hit.asset.extracted_text_preview or "")[:240] or None,
            passage=hit.chunk.content.strip()[:PASSAGE_CHARS] if hit.chunk else None,
            page_number=hit.chunk.page_number if hit.chunk else None,
            heading=hit.chunk.heading if hit.chunk else None,
            reasons=list(hit.reasons),
        )
        for hit in hits
    ]
