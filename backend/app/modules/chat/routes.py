from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer import Answer
from app.db.models_system import Conversation
from app.db.session import get_db
from app.modules.chat import conversations
from app.modules.chat.rag import answer_scoped_question

logger = logging.getLogger("solid_engine.routes_rag")

router = APIRouter(prefix="/api/chat", tags=["scoped-rag-chat"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    scope_type: Literal["PROJECT", "CATEGORY"] | None = None
    scope_id: uuid.UUID | None = None
    provider: Literal["auto", "local", "deepseek", "claude"] = "auto"
    top_k: int | None = Field(default=None, ge=1, le=12)  # None = the CHAT_TOP_K setting
    # A kept chat this question goes on with. Its scope holds, whatever is sent here.
    conversation_id: uuid.UUID | None = None


class Citation(Answer):
    index: int
    asset_id: str
    filename: str
    full_path: str
    snippet: str
    # Only for a passage from a page or a heading, not for a whole file.
    page_number: int | None = None
    heading: str | None = None
    chunk_index: int | None = None


class ChatAnswer(Answer):
    answer: str
    model_used: str
    method: str
    note: str | None
    is_private_local: bool
    citations: list[Citation]


@router.post("/ask", response_model=ChatAnswer, response_model_exclude_unset=True)
async def ask_projects(payload: AskRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """Ask a question scoped to a Project, Personal Category, or all tracked files.

    Answers at the best level available (local/cloud AI, else the best-matching passages); an
    unexpected failure returns a plain notice instead of a 500.
    """
    scope_type: str | None = payload.scope_type
    scope_id = payload.scope_id
    conversation = None
    earlier: dict = {}
    if payload.conversation_id:
        conversation = await db.get(Conversation, payload.conversation_id)
        if conversation is None:
            raise HTTPException(404, "This chat is not there.")
        scope_type, scope_id = conversation.scope_type, conversation.scope_id
    try:
        if conversation:
            turns = await conversations.turns_of(db, conversation.id)
            stays = await conversations.stays_here(db, conversation, turns)
            earlier = {
                "history": conversations.said_before(turns),
                "search_question": conversations.search_words(turns, payload.question),
                "stays_here": stays.here,
                "stays_for_good": stays.for_good,
                "history_files": stays.files,
                "history_ids": stays.ids,
            }
        result = await answer_scoped_question(
            db,
            question=payload.question,
            scope_type=scope_type,
            scope_id=scope_id,
            provider=payload.provider,
            top_k=payload.top_k,
            **earlier,
        )
        private = result.pop("private_context", True)
        used_files = result.pop("used_files", [])
        if conversation:
            if not await conversations.keep_turn(
                db,
                conversation.id,
                payload.question,
                result,
                private=private,
                used_files=used_files,
            ):
                logger.info("A chat was deleted while its answer was made.")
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
    return result


class ConversationStart(BaseModel):
    scope_type: Literal["PROJECT", "CATEGORY"] | None = None
    scope_id: uuid.UUID | None = None


class ConversationRename(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Write a name.")
        return value.strip()


class ConversationRead(Answer):
    id: uuid.UUID
    title: str
    scope_type: str | None
    scope_id: uuid.UUID | None
    private: bool  # answered on this computer only
    updated_at: datetime


class TurnRead(Answer):
    question: str
    answer: str
    model_used: str
    method: str
    note: str | None
    citations: list[Citation]
    forgotten: bool  # the answer was removed with a sealed or purged file
    created_at: datetime


class ConversationWithTurns(ConversationRead):
    turns: list[TurnRead]


class ConversationRemoved(Answer):
    removed: bool


def _read(conversation: Conversation) -> dict:
    return {name: getattr(conversation, name) for name in ConversationRead.model_fields}


async def _there(db: AsyncSession, conversation_id: uuid.UUID) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(404, "This chat is not there.")
    return conversation


@router.get("/conversations", response_model=list[ConversationRead])
async def list_conversations(db: AsyncSession = Depends(get_db)) -> list[dict]:
    newest = select(Conversation).order_by(Conversation.updated_at.desc())
    return [_read(c) for c in await db.scalars(newest)]


@router.post("/conversations", response_model=ConversationRead, status_code=201)
async def start_conversation(
    payload: ConversationStart, db: AsyncSession = Depends(get_db)
) -> dict:
    if (payload.scope_type is None) != (payload.scope_id is None):
        raise HTTPException(422, "A scope needs both its kind and its id.")
    conversation = Conversation(
        title=conversations.UNNAMED, scope_type=payload.scope_type, scope_id=payload.scope_id
    )
    db.add(conversation)
    await db.commit()
    return _read(conversation)


@router.get("/conversations/{conversation_id}", response_model=ConversationWithTurns)
async def read_conversation(conversation_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> dict:
    conversation = await _there(db, conversation_id)
    turns = await conversations.turns_of(db, conversation_id)
    return {
        **_read(conversation),
        "turns": [{name: getattr(t, name) for name in TurnRead.model_fields} for t in turns],
    }


@router.patch("/conversations/{conversation_id}", response_model=ConversationRead)
async def rename_conversation(
    conversation_id: uuid.UUID, payload: ConversationRename, db: AsyncSession = Depends(get_db)
) -> dict:
    conversation = await _there(db, conversation_id)
    conversation.title = payload.title
    await db.commit()
    return _read(conversation)


@router.delete("/conversations/{conversation_id}", response_model=ConversationRemoved)
async def delete_conversation(
    conversation_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> ConversationRemoved:
    await db.delete(await _there(db, conversation_id))  # its turns go with it
    await db.commit()
    return ConversationRemoved(removed=True)
