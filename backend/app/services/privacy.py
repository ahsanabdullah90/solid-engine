from __future__ import annotations

import asyncio
import re
import uuid
from collections import OrderedDict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Asset, WatchedRoot

SENSITIVE_PATTERNS = re.compile(
    r"(passport|cnic|nadra|ssn|social.?security|iban|routing.?number|bank.?statement|"
    r"tax.?return|medical|prescription|lab.?report|password|recovery.?key|private.?key)",
    re.IGNORECASE,
)


def is_text_sensitive(text: str) -> bool:
    """True if any sensitive keyword appears anywhere in the text (no length limit)."""
    return bool(SENSITIVE_PATTERNS.search(text))


def cloud_filename(name: str) -> str:
    """File name only, for cloud payloads: folders and the user's name are removed."""
    base = Path(name.replace("\\", "/")).name
    user = Path.home().name
    if user and len(user) >= 3:
        base = re.sub(re.escape(user), "[user]", base, flags=re.IGNORECASE)
    return base


CONSENT_NOTIFY_KEY = "solid_engine:cloud_consent:notified"
CONSENT_NOTIFY_SECONDS = 600


def needs_cloud_consent(ext: str | None, text: str, min_chars: int) -> bool:
    """An image whose readable text is too short to check for private content."""
    from app.services.extractors import IMAGE_EXTENSIONS

    return (ext or "").lower() in IMAGE_EXTENSIONS and len(text.strip()) < min_chars


async def _notify_consent_needed() -> None:
    """One live notification per window, so a batch of photos does not flood the screen."""
    from redis.asyncio import Redis

    from app.config import settings
    from app.services.event_bus import publish_event

    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        first = await client.set(CONSENT_NOTIFY_KEY, "1", nx=True, ex=CONSENT_NOTIFY_SECONDS)
        await client.aclose()
    except Exception:
        return
    if first:
        await publish_event(
            "CLOUD_CONSENT_NEEDED",
            "Some files need your OK before they go to Claude",
            "Open Inbox & Smart Rules to decide. Nothing has been sent.",
            severity="warning",
        )


async def cloud_consent_block(db: AsyncSession, asset: Asset) -> bool:
    """True if this file must not go to the cloud yet: it cannot be checked and has no approved send.

    Opens one CLOUD_SEND proposal per file (if none is waiting) and sends one notification per window.
    """
    from app.config import settings
    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus

    if not needs_cloud_consent(
        asset.ext, asset.extracted_text_preview or "", settings.cloud_consent_min_text_chars
    ):
        return False
    base = (
        ActionProposal.asset_id == asset.id,
        ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
    )
    approved = await db.scalar(
        select(ActionProposal.id)
        .where(*base, ActionProposal.status == ProposalStatus.APPROVED)
        .limit(1)
    )
    if approved is not None:
        return False
    kept_local = await db.scalar(
        select(ActionProposal.id)
        .where(*base, ActionProposal.status == ProposalStatus.REJECTED)
        .limit(1)
    )
    if kept_local is not None:
        return True
    waiting = await db.scalar(
        select(ActionProposal.id)
        .where(*base, ActionProposal.status == ProposalStatus.PROPOSED)
        .limit(1)
    )
    if waiting is None:
        root = await db.get(WatchedRoot, asset.root_id)
        if root is not None and root.local_only:
            return True  # a private folder is never asked about: nothing of it is sent
        db.add(
            ActionProposal(
                asset_id=asset.id,
                action_type=ProposalActionType.CLOUD_SEND,
                status=ProposalStatus.PROPOSED,
                payload={"filename": cloud_filename(asset.filename)},
                reason="This image has too little readable text to check for private content.",
            )
        )
        await db.commit()
        await _notify_consent_needed()
    return True


async def revoke_cloud_sends(db: AsyncSession, root_id: uuid.UUID) -> None:
    """A folder became private: no send of its files that waits or was approved goes ahead.

    They are kept local, also if the folder later allows cloud AI again. Does not commit.
    """
    from datetime import UTC, datetime

    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus

    await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
            ActionProposal.status.in_([ProposalStatus.PROPOSED, ProposalStatus.APPROVED]),
            ActionProposal.asset_id.in_(select(Asset.id).where(Asset.root_id == root_id)),
        )
        .values(status=ProposalStatus.REJECTED, decided_at=datetime.now(UTC))
    )


async def linked_to_private_category(db: AsyncSession, asset_id: uuid.UUID) -> bool:
    """True if the asset is linked to a sensitive category, or to a child of one, and the setting is on."""
    from app.db.models import AssetLink, Category, LinkTargetType
    from app.services.runtime_settings import get_runtime_value

    if not await get_runtime_value(db, "private_categories_stay_local"):
        return False
    parent = aliased(Category)
    stmt = (
        select(AssetLink.id)
        .join(Category, Category.id == AssetLink.target_id)
        .outerjoin(parent, parent.id == Category.parent_id)
        .where(
            AssetLink.asset_id == asset_id,
            AssetLink.target_type == LinkTargetType.CATEGORY,
            or_(Category.is_sensitive.is_(True), parent.is_sensitive.is_(True)),
        )
        .limit(1)
    )
    return (await db.scalar(stmt)) is not None


def is_private_content(
    local_only: bool,
    text: str,
    category_sensitive: bool = False,
    private_categories_stay_local: bool = True,
) -> bool:
    """Single rule for whether a file must stay on this computer."""
    if local_only:
        return True
    if is_text_sensitive(text):
        return True
    return bool(category_sensitive and private_categories_stay_local)


def detect_sensitivity(full_path: str, filename: str, preview: str, root_local_only: bool) -> bool:
    """Pure privacy gate: flags sensitive personal/financial/identity content for local-only handling."""
    return is_private_content(root_local_only, f"{full_path}\n{filename}\n{preview}")


# Whether a file's own path, name and preview read as private, per (file, change time). A file
# that changes gets a new time, so it is read again. Every write that changes a path or a preview
# moves the time (only hashes and scan marks keep it: app/db/change_time.py).
_READS_PRIVATE: OrderedDict[tuple[uuid.UUID, datetime], bool] = OrderedDict()
READS_PRIVATE_KEPT = 100_000
_READ_AT_ONCE = 500


def _read_files(rows: Sequence[Any]) -> list[tuple[tuple[uuid.UUID, datetime], bool]]:
    """Which of these files read as private; stops at the first that does. Runs in a thread."""
    found = []
    for asset_id, changed, full_path, filename, preview in rows:
        hit = detect_sensitivity(full_path, filename, preview or "", False)
        found.append(((asset_id, changed), hit))
        if hit:
            break
    return found


async def _any_reads_private(db: AsyncSession, files: list[tuple[uuid.UUID, datetime]]) -> bool:
    unseen = []
    for key in files:
        known = _READS_PRIVATE.get(key)
        if known is None:
            unseen.append(key[0])
            continue
        _READS_PRIVATE.move_to_end(key)
        if known:
            return True
    for start in range(0, len(unseen), _READ_AT_ONCE):
        rows = await db.execute(
            select(
                Asset.id,
                Asset.updated_at,
                Asset.full_path,
                Asset.filename,
                Asset.extracted_text_preview,
            ).where(Asset.id.in_(unseen[start : start + _READ_AT_ONCE]))
        )
        found = await asyncio.to_thread(_read_files, rows.all())
        _READS_PRIVATE.update(found)
        while len(_READS_PRIVATE) > READS_PRIVATE_KEPT:
            _READS_PRIVATE.popitem(last=False)
        if found and found[-1][1]:
            return True
    return False


async def private_targets(db: AsyncSession) -> set[uuid.UUID]:
    """Ids of the projects and categories whose names stay on this computer. Read fresh each time.

    A category is private when it, or one above it, is marked sensitive or reads like it. A
    project is private when its own words or folder do, or when any file linked to it is in a
    local-only folder, reads as private, or is linked to a private category.
    """
    from app.db.models import AssetLink, Category, LinkTargetType, Project

    categories = {c.id: c for c in (await db.scalars(select(Category))).all()}

    def category_private(category_id: uuid.UUID | None) -> bool:
        seen: set[uuid.UUID] = set()
        while category_id in categories and category_id not in seen:
            seen.add(category_id)
            category = categories[category_id]
            if category.is_sensitive or is_text_sensitive(
                f"{category.name}\n{category.description or ''}"
            ):
                return True
            category_id = category.parent_id
        return False

    private_categories = {c for c in categories if category_private(c)}
    private = set(private_categories)

    local_roots = [
        Path(path)
        for path in await db.scalars(
            select(WatchedRoot.root_path).where(WatchedRoot.local_only.is_(True))
        )
    ]
    for project in (await db.scalars(select(Project))).all():
        folder = project.canonical_folder
        words = [project.name, project.description, folder, *(project.keywords or [])]
        if is_text_sensitive("\n".join(str(w) for w in words if w)) or (
            folder and any(Path(folder).is_relative_to(root) for root in local_roots)
        ):
            private.add(project.id)

    # What the database can answer alone, before any file is read.
    category_link = aliased(AssetLink)
    private.update(
        await db.scalars(
            select(AssetLink.target_id)
            .join(Asset, Asset.id == AssetLink.asset_id)
            .join(WatchedRoot, WatchedRoot.id == Asset.root_id)
            .where(
                AssetLink.target_type == LinkTargetType.PROJECT,
                or_(
                    WatchedRoot.local_only.is_(True),
                    Asset.id.in_(
                        select(category_link.asset_id).where(
                            category_link.target_type == LinkTargetType.CATEGORY,
                            category_link.target_id.in_(private_categories),
                        )
                    ),
                ),
            )
            .distinct()
        )
    )

    rest: dict[uuid.UUID, list[tuple[uuid.UUID, datetime]]] = {}
    for project_id, asset_id, changed in await db.execute(
        select(AssetLink.target_id, Asset.id, Asset.updated_at)
        .join(Asset, Asset.id == AssetLink.asset_id)
        .where(
            AssetLink.target_type == LinkTargetType.PROJECT,
            AssetLink.target_id.not_in(private),
        )
    ):
        rest.setdefault(project_id, []).append((asset_id, changed))
    for project_id, files in rest.items():
        if await _any_reads_private(db, files):
            private.add(project_id)
    return private
