from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.project_rag import answer_scoped_question

router = APIRouter(prefix="/api/chat", tags=["scoped-rag-chat"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    scope_type: Literal["PROJECT", "CATEGORY"] | None = None
    scope_id: uuid.UUID | None = None
    provider: Literal["auto", "local", "deepseek", "claude"] = "auto"
    top_k: int = Field(default=6, ge=1, le=12)


@router.post("/ask")
async def ask_projects(payload: AskRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """Ask a natural-language question scoped to a Project, Personal Category, or all tracked files."""
    return await answer_scoped_question(
        db,
        question=payload.question,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        provider=payload.provider,
        top_k=payload.top_k,
    )
