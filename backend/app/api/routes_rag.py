from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services.project_rag import answer_scoped_question

logger = logging.getLogger("solid_engine.routes_rag")

router = APIRouter(prefix="/api/chat", tags=["scoped-rag-chat"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    scope_type: Literal["PROJECT", "CATEGORY"] | None = None
    scope_id: uuid.UUID | None = None
    provider: Literal["auto", "local", "deepseek", "claude"] = "auto"
    top_k: int | None = Field(default=None, ge=1, le=12)  # None = the CHAT_TOP_K setting


@router.post("/ask")
async def ask_projects(payload: AskRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """Ask a question scoped to a Project, Personal Category, or all tracked files.

    Answers at the best level available (local/cloud AI, else the best-matching passages); an
    unexpected failure returns a plain notice instead of a 500.
    """
    try:
        return await answer_scoped_question(
            db,
            question=payload.question,
            scope_type=payload.scope_type,
            scope_id=payload.scope_id,
            provider=payload.provider,
            top_k=payload.top_k,
        )
    except Exception:
        logger.exception("Project chat failed")
        return {
            "answer": "The chat could not search your files just now. Please try again.",
            "model_used": "none",
            "method": "passages",
            "note": "Something went wrong while searching; nothing was sent to the cloud.",
            "is_private_local": True,
            "citations": [],
        }
