from __future__ import annotations

import asyncio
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
from app.db.words import passage_parts, question_words
from app.services.embeddings import embed
from app.services.passage_search import find_files
from app.services.read_result import read_note
from app.services.search_filters import SearchFilters, within_limits

router = APIRouter(prefix="/api", tags=["gpu-and-search"])


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    use_semantic: bool = True
    limit: int = Field(default=20, ge=1, le=100)
    filters: SearchFilters = Field(default_factory=SearchFilters)


class PassagePart(BaseModel):
    text: str
    marked: bool = Field(description="One of the words searched for.")


class SearchHit(BaseModel):
    asset_id: uuid.UUID
    filename: str
    full_path: str
    status: str
    score: float
    preview: str | None
    passage: list[PassagePart] = Field(
        description="The best passage around the words; empty when the file has none."
    )
    page_number: int | None
    heading: str | None
    reasons: list[str] = Field(description='Why it was found: "words", "name", "meaning".')
    read_note: str | None = Field(default=None, description="What the reading left out, if any.")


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
        filters=payload.filters,
    )
    words = question_words(payload.query)
    notes = await asyncio.to_thread(lambda: [read_note(hit.asset) for hit in hits])
    return [
        SearchHit(
            asset_id=hit.asset.id,
            filename=hit.asset.filename,
            full_path=hit.asset.full_path,
            status=hit.asset.status.value,
            score=hit.score,
            preview=(hit.asset.extracted_text_preview or "")[:240] or None,
            passage=[
                PassagePart(text=text, marked=marked)
                for text, marked in passage_parts(hit.chunk.content, words)
            ]
            if hit.chunk
            else [],
            page_number=hit.chunk.page_number if hit.chunk else None,
            heading=hit.chunk.heading if hit.chunk else None,
            reasons=list(hit.reasons),
            read_note=note,
        )
        for hit, note in zip(hits, notes, strict=True)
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

    @field_validator("filters", mode="before")
    @classmethod
    def _old_dates(cls, value: object) -> object:
        return within_limits(value) if isinstance(value, dict) else value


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
    return await search_assets(
        SearchRequest(
            query=saved.query, filters=SearchFilters.model_validate(within_limits(saved.filters))
        ),
        db,
    )


@router.delete("/searches/{search_id}", response_model=SavedSearchRemoved)
async def delete_saved_search(
    search_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> SavedSearchRemoved:
    await db.delete(await _saved(db, search_id))
    await db.commit()
    return SavedSearchRemoved(removed=True)
