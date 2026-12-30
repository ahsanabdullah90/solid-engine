"""Rules suggested from files the owner filed: found, then checked against every listed file.

A suggested rule is always switched off. It is offered only when no file it matches was filed
somewhere else, or had this target taken from it. Words come from file names only.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import suggestions
from app.db.models import Asset, AssetLink, AssetStatus, LinkTargetType, Suggestion
from app.db.models_rules import SmartRule
from app.modules.rules.feedback_learning import (
    _arrival_paths,
    find_first_matching_rule,
    name_words,
    offer_rule,
)
from app.services.event_bus import publish_event

logger = logging.getLogger("solid_engine.learning")

ENOUGH_FILES = 3
BATCH = 1000
LOOK_SECONDS = 240  # for finding and checking together; the job itself is stopped at 300
NEUTRAL_NAME = "Files in this folder"
_AGAINST = (
    suggestions.REJECTED,
    suggestions.UNLINKED,
    suggestions.LINKED_ELSEWHERE,
    suggestions.UNDONE,
)
_GONE = (AssetStatus.MISSING, AssetStatus.QUARANTINED, AssetStatus.ARCHIVED)


# What had been filed and decided at the last complete look. A restarted worker looks once more.
_seen: dict[str, tuple[object, ...]] = {}


async def _filed_and_decided(db: AsyncSession) -> tuple[object, ...]:
    links = await db.execute(
        select(func.count(), func.max(AssetLink.created_at)).where(
            AssetLink.verified_by_user.is_(True)
        )
    )
    return (*links.one(), await db.scalar(select(func.max(Suggestion.decided_at))))


async def find_groups(db: AsyncSession, deadline: float) -> None:
    """Suggest a rule for each target whose confirmed files of one folder and type share words."""
    now = await _filed_and_decided(db)
    if now == _seen.get("at"):
        return
    rows = (
        await db.execute(
            select(
                AssetLink.target_type,
                AssetLink.target_id,
                Asset.id,
                Asset.full_path,
                Asset.ext,
            )
            .join(Asset, Asset.id == AssetLink.asset_id)
            .where(AssetLink.verified_by_user.is_(True), Asset.status != AssetStatus.ARCHIVED)
        )
    ).all()
    arrivals = await _arrival_paths(db, rows)
    groups: dict[tuple[LinkTargetType, uuid.UUID, Path, str], list[set[str]]] = {}
    for row in rows:
        path = arrivals[row.id]
        key = (row.target_type, row.target_id, path.parent, row.ext)
        groups.setdefault(key, []).append(name_words(path.name))
    for (target_type, target_id, folder, ext), names in groups.items():
        if time.monotonic() > deadline:
            return  # looked at again next time
        shared = Counter(word for words in names for word in words)
        most = max(shared.values(), default=0)
        if most < ENOUGH_FILES:
            continue
        words = sorted(word for word, count in shared.items() if count == most)
        if sum(set(words) <= name for name in names) >= ENOUGH_FILES:
            await offer_rule(db, folder, ext, words, target_type, target_id)
    _seen["at"] = now


async def check_rule(db: AsyncSession, rule: SmartRule, deadline: float) -> bool:
    """Run a waiting rule over every listed file. False if there was no time to finish."""
    matched = there = 0
    last: uuid.UUID | None = None
    while True:
        if time.monotonic() > deadline:
            return False
        query = select(Asset.id, Asset.full_path, Asset.filename, Asset.ext).where(
            Asset.status.notin_(_GONE)
        )
        if last is not None:
            query = query.where(Asset.id > last)
        batch = (await db.execute(query.order_by(Asset.id).limit(BATCH))).all()
        if not batch:
            break
        last = batch[-1].id
        # The very function that runs rules, so the check cannot test something else.
        hits = [
            row.id
            for row in batch
            if find_first_matching_rule(
                [rule], full_path=row.full_path, filename=row.filename, ext=row.ext, preview=""
            )
        ]
        if not hits:
            continue
        matched += len(hits)
        links = await db.execute(
            select(AssetLink.asset_id, AssetLink.target_id).where(
                AssetLink.asset_id.in_(hits), AssetLink.target_type == rule.target_type
            )
        )
        filed: dict[uuid.UUID, set[uuid.UUID]] = {}
        for asset_id, target_id in links.all():
            filed.setdefault(asset_id, set()).add(target_id)
        here = {a for a, targets in filed.items() if rule.target_id in targets}
        there += len(here)
        taken_away = await db.scalar(
            select(Suggestion.id)
            .where(
                Suggestion.asset_id.in_(hits),
                Suggestion.target_type == rule.target_type,
                Suggestion.target_id == rule.target_id,
                Suggestion.outcome.in_(_AGAINST),
            )
            .limit(1)
        )
        if taken_away is not None or set(filed) - here:
            rule.check_pending = False
            rule.dismissed_at = datetime.now(UTC)  # kept, so it is not suggested again
            await db.commit()
            return True
    rule.check_pending = False
    rule.checked_at = datetime.now(UTC)
    rule.matched_files, rule.filed_there = matched, there
    await db.commit()
    said = "" if rule.name.startswith(NEUTRAL_NAME) else f"{rule.name}. "
    await publish_event(
        "RULE_SUGGESTED",
        "New rule suggested",
        f"{said}Switch it on in the Inbox if it looks right.",
        payload={"rule_id": str(rule.id)},
    )
    return True


async def suggest_and_check(db: AsyncSession) -> int:
    """Find new groups, then check the waiting ones. Returns how many are still waiting."""
    deadline = time.monotonic() + LOOK_SECONDS
    await find_groups(db, deadline)
    waiting = (
        await db.scalars(
            select(SmartRule).where(
                SmartRule.check_pending.is_(True), SmartRule.dismissed_at.is_(None)
            )
        )
    ).all()
    left = len(waiting)
    for rule in waiting:
        if not await check_rule(db, rule, deadline):
            break
        left -= 1
    return left
