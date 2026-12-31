"""Project chats that are kept, and what keeps a private one on this computer.

A kept chat is tied to one scope. Once a turn used something private, the chat is private to its
end: it is answered on this computer only, because an earlier answer repeats what was private.
Everything earlier turns used is checked again before each new one, so a file, folder or
category made private later counts for old turns too.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Asset, utcnow
from app.db.models_system import Conversation, ConversationTurn
from app.modules.chat.rag import _load_privacy_facts, context_is_private
from app.services.privacy import detect_sensitivity

UNNAMED = "New chat"  # until the first question, or a name the owner gives
HISTORY_TURNS = 3  # how many earlier turns the AI is shown
HISTORY_CHARS = 600  # of each question and each answer
SEARCH_CHARS = 1000
# "[1]" or "[1, 2]" in an earlier answer: in the next turn that number is another file.
_MARK = re.compile(r"\s*\[\s*\d+(?:\s*,\s*\d+)*\s*\]")


class Stays(NamedTuple):
    """What earlier turns mean for the next one."""

    here: bool = False  # this turn is answered on this computer
    for_good: bool = False  # and every later one
    files: list[str] = []  # noqa: RUF012 - names of the files the history draws on
    ids: list[uuid.UUID] = []  # noqa: RUF012 - those files, asked about again before a send


async def turns_of(db: AsyncSession, conversation_id: uuid.UUID) -> list[ConversationTurn]:
    return list(
        await db.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.conversation_id == conversation_id)
            .order_by(ConversationTurn.position)
        )
    )


def search_words(turns: list[ConversationTurn], question: str) -> str:
    """What a follow-up is searched with: the question before it too. No AI rewrites it."""
    if not turns:
        return question
    return f"{question}\n{turns[-1].question}"[:SEARCH_CHARS]


def said_before(turns: list[ConversationTurn]) -> str:
    """The earlier turns as the AI reads them. A list of passages is not repeated."""
    lines: list[str] = []
    for turn in turns[-HISTORY_TURNS:]:
        lines.append(f"Question: {turn.question[:HISTORY_CHARS]}")
        if turn.method != "passages" and turn.answer:
            lines.append(f"Answer: {_MARK.sub('', turn.answer)[:HISTORY_CHARS]}")
    return "\n".join(lines)


async def stays_here(
    db: AsyncSession, conversation: Conversation, turns: list[ConversationTurn]
) -> Stays:
    """Whether what was said so far may leave this computer, and which files it draws on."""
    used = {uuid.UUID(i) for t in turns for i in t.asset_ids}
    assets = list(await db.scalars(select(Asset).where(Asset.id.in_(used)))) if used else []
    shown = {i for t in turns[-HISTORY_TURNS:] for i in t.asset_ids}
    files = sorted({a.filename for a in assets if str(a.id) in shown})
    said = [t.question for t in turns] + [t.answer for t in turns]
    said += [str(c.get("snippet") or "") for t in turns for c in t.citations]
    if (
        conversation.private
        or any(detect_sensitivity("", "", text, False) for text in said if text)
        or len(assets) != len(used)  # what cannot be checked stays
    ):
        return Stays(True, True, files, list(used))
    local_roots, sensitive_ids = await _load_privacy_facts(db, assets)

    def private_by(*, lasting: bool) -> bool:
        return context_is_private(
            [("", asset) for asset in assets],
            scope_sensitive=False,
            local_only_roots=local_roots,
            sensitive_asset_ids=sensitive_ids,
            lasting=lasting,
        )

    return Stays(private_by(lasting=False), private_by(lasting=True), files, list(used))


async def keep_turn(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    question: str,
    result: dict[str, Any],
    *,
    private: bool,
    used_files: list[str],
) -> bool:
    """Store one turn. False when the chat was deleted while the answer was being made."""
    # The row's lock: two answers at once get two places, and neither takes "private" back.
    conversation = await db.get(
        Conversation, conversation_id, with_for_update=True, populate_existing=True
    )
    if conversation is None:
        return False
    last = await db.scalar(
        select(func.max(ConversationTurn.position)).where(
            ConversationTurn.conversation_id == conversation_id
        )
    )
    citations = result["citations"]
    db.add(
        ConversationTurn(
            conversation_id=conversation_id,
            position=(last or 0) + 1,
            question=question,
            answer=result["answer"],
            model_used=result["model_used"],
            method=result["method"],
            note=result["note"],
            citations=citations,
            asset_ids=used_files,
        )
    )
    conversation.private = conversation.private or private
    conversation.updated_at = utcnow()
    if not last and conversation.title == UNNAMED:
        conversation.title = question[:200]
    await db.commit()
    return True
