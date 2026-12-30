from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models_system import SavedSearch
from app.db.session import get_db
from app.modules.search.hybrid import hybrid_search_assets
from app.services.embeddings import embed
from app.services.search_filters import SearchFilters

router = APIRouter(prefix="/api", tags=["gpu-and-search"])


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    use_semantic: bool = True
    limit: int = Field(default=20, ge=1, le=100)
    filters: SearchFilters = Field(default_factory=SearchFilters)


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


class SavedSearchWrite(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    query: str = Field(..., min_length=1, max_length=500)
    filters: SearchFilters = Field(default_factory=SearchFilters)

    @field_validator("name", "query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Write something here.")
        return value.strip()


class SavedSearchRead(Answer):
    id: uuid.UUID
    name: str
    query: str
    filters: SearchFilters
    created_at: datetime


class SavedSearchRemoved(Answer):
    removed: bool


@router.get("/searches", response_model=list[SavedSearchRead])
async def list_saved_searches(db: AsyncSession = Depends(get_db)) -> list[SavedSearch]:
    return list((await db.scalars(select(SavedSearch).order_by(SavedSearch.name))).all())


@router.post("/searches", response_model=SavedSearchRead, status_code=201)
async def save_search(payload: SavedSearchWrite, db: AsyncSession = Depends(get_db)) -> SavedSearch:
    saved = SavedSearch(
        name=payload.name,
        query=payload.query,
        filters=payload.filters.model_dump(mode="json", exclude_none=True),
    )
    db.add(saved)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "A saved search already has this name.") from exc
    return saved


async def _saved(db: AsyncSession, search_id: uuid.UUID) -> SavedSearch:
    saved = await db.get(SavedSearch, search_id)
    if saved is None:
        raise HTTPException(404, "This saved search is not there.")
    return saved


@router.post("/searches/{search_id}/run", response_model=list[SearchHit])
async def run_saved_search(
    search_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> list[SearchHit]:
    saved = await _saved(db, search_id)
    return await search_assets(SearchRequest(query=saved.query, filters=saved.filters), db)


@router.delete("/searches/{search_id}", response_model=SavedSearchRemoved)
async def delete_saved_search(
    search_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> SavedSearchRemoved:
    await db.delete(await _saved(db, search_id))
    await db.commit()
    return SavedSearchRemoved(removed=True)
