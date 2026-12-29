"""What sorting suggested and what the owner made of it, so that how often it is right can be counted.

One row per target a method suggested for a file's content. The owner's latest decision about
that file and target is the outcome of every such row. It stays in the local database.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.ids import parse_uuid_safe
from app.db.models import (
    ActionProposal,
    Asset,
    Category,
    LinkTargetType,
    Project,
    ProposalActionType,
    Suggestion,
)

APPROVED = "approved"
REJECTED = "rejected"
LINKED = "linked"  # filed there by hand
LINKED_ELSEWHERE = "linked_elsewhere"  # filed by hand somewhere else of the same kind
UNLINKED = "unlinked"  # the link was removed as wrong


async def record(
    db: AsyncSession,
    asset: Asset,
    target_type: Any,
    target_id: Any,
    confidence: float,
    method: str,
) -> None:
    """Keep one suggestion, however sure it was. The same one again adds nothing. No commit."""
    target = parse_uuid_safe(target_id)
    if target_type not in ("PROJECT", "CATEGORY") or target is None:
        return
    kind = LinkTargetType(target_type)
    if not await db.get(Project if kind == LinkTargetType.PROJECT else Category, target):
        return  # a target that does not exist suggests nothing
    same = await db.scalar(
        select(Suggestion)
        .where(
            Suggestion.asset_id == asset.id,
            Suggestion.file_sha256.is_not_distinct_from(asset.sha256),
            Suggestion.target_type == kind,
            Suggestion.target_id == target,
            Suggestion.method == method,
        )
        .limit(1)
    )
    if same:
        same.confidence = confidence
        return
    db.add(
        Suggestion(
            asset_id=asset.id,
            file_sha256=asset.sha256,
            target_type=kind,
            target_id=target,
            confidence=confidence,
            method=method,
        )
    )


async def decide(
    db: AsyncSession,
    asset_id: uuid.UUID,
    target_type: LinkTargetType,
    target_id: uuid.UUID,
    outcome: str,
) -> None:
    """The owner's latest word on this file going there. No commit."""
    await db.execute(
        update(Suggestion)
        .where(
            Suggestion.asset_id == asset_id,
            Suggestion.target_type == target_type,
            Suggestion.target_id == target_id,
        )
        .values(outcome=outcome, decided_at=datetime.now(UTC))
    )


async def answered(db: AsyncSession, proposal: ActionProposal, outcome: str) -> None:
    """The owner approved or rejected a waiting move or link. No commit."""
    if proposal.action_type not in (ProposalActionType.MOVE, ProposalActionType.LINK):
        return
    try:
        kind = LinkTargetType(proposal.payload["target_type"])
        target = uuid.UUID(proposal.payload["target_id"])
    except (KeyError, ValueError, TypeError):
        return
    await decide(db, proposal.asset_id, kind, target, outcome)


async def filed_by_hand(
    db: AsyncSession, asset_id: uuid.UUID, target_type: LinkTargetType, target_id: uuid.UUID
) -> None:
    """Right for a suggestion of this target, wrong for an undecided other one of its kind."""
    await decide(db, asset_id, target_type, target_id, LINKED)
    await db.execute(
        update(Suggestion)
        .where(
            Suggestion.asset_id == asset_id,
            Suggestion.target_type == target_type,
            Suggestion.target_id != target_id,
            Suggestion.outcome.is_(None),
        )
        .values(outcome=LINKED_ELSEWHERE, decided_at=datetime.now(UTC))
    )
