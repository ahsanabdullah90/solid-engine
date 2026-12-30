"""Remove what was taken from a file that is sealed in the vault or purged.

The file's name, its record and the audit entries stay. Text, search numbers, summary, tags,
the expiry passage, the thumbnail, stopped sorting runs and cached AI answers go: without this a
sealed file's words could still be found by search and sent with a chat question.
"""

from __future__ import annotations

import logging
import uuid

from redis.asyncio import Redis
from sqlalchemy import delete, exists, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import (
    ActionProposal,
    Asset,
    AssetChunk,
    AssetLink,
    AssetStatus,
    DuplicateGroup,
    DuplicateMember,
    ProposalStatus,
)
from app.db.models_expiry import TrackedExpiry
from app.db.models_vault import VaultItem, VaultItemStatus
from app.services.asset_files import openable_path
from app.services.extractors import stored_thumbnail

logger = logging.getLogger("solid_engine.forget")

_CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


async def forget_content(db: AsyncSession, asset: Asset) -> None:
    """Remove everything taken from the file. Does not commit."""
    await db.execute(delete(AssetChunk).where(AssetChunk.asset_id == asset.id))
    thumbnail = stored_thumbnail(asset.thumbnail_path)
    if thumbnail is not None and thumbnail.name == f"{asset.id}.png":
        try:
            thumbnail.unlink()  # the app's own picture of the file, never the file
        except OSError as exc:  # the nightly cleanup takes a picture of an archived file
            logger.warning("A thumbnail could not be removed (%s).", type(exc).__name__)
    asset.thumbnail_path = None
    asset.summary = None
    asset.extracted_text_preview = None
    asset.embedding = None
    asset.embedding_model = None
    asset.tags = []
    asset.text_source = None
    asset.text_sha256 = None
    # No current reading: a file that comes back is read again.
    asset.reader_version = None
    asset.read_sha256 = None
    await db.execute(
        update(TrackedExpiry)
        .where(TrackedExpiry.asset_id == asset.id)
        .values(extracted_snippet=None, title=asset.filename[:256])
    )
    await db.execute(update(AssetLink).where(AssetLink.asset_id == asset.id).values(rationale=None))
    await db.execute(
        update(ActionProposal).where(ActionProposal.asset_id == asset.id).values(reason=None)
    )
    # The sorting run that would carry an open question on is removed, so the question closes.
    await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.asset_id == asset.id, ActionProposal.status == ProposalStatus.PROPOSED
        )
        .values(status=ProposalStatus.EXPIRED)
    )
    await db.execute(
        update(DuplicateGroup)
        .where(
            DuplicateGroup.id.in_(
                select(DuplicateMember.group_id).where(DuplicateMember.asset_id == asset.id)
            )
        )
        .values(diff_summary=None)
    )
    await _forget_sorting_runs(db, asset.id)
    await _forget_cached_answers(asset.sha256)


async def _forget_sorting_runs(db: AsyncSession, asset_id: uuid.UUID) -> None:
    for table in _CHECKPOINT_TABLES:
        if await db.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}):
            await db.execute(
                text(f"DELETE FROM {table} WHERE thread_id LIKE :run"),  # noqa: S608 - fixed names
                {"run": f"asset-{asset_id}-%"},
            )


async def _forget_cached_answers(sha256: str | None) -> None:
    """Chat answers cannot be told apart by file, so all of them go. They last a day anyway."""
    patterns = ["solid_engine:chatcache:*"]
    if sha256:
        patterns += [
            f"solid_engine:sortcache:v1:{sha256}:*",
            f"solid_engine:expirycache:v1:{sha256}",
        ]
    try:
        client = Redis.from_url(settings.redis_url)
        try:
            for pattern in patterns:
                async for key in client.scan_iter(match=pattern):
                    await client.delete(key)
        finally:
            await client.aclose()
    except Exception as exc:  # each answer expires by itself
        logger.warning("Cached answers could not be removed (%s).", type(exc).__name__)


def bring_back(asset: Asset) -> None:
    """A restored file is where it was: it is a new file again and is read again."""
    asset.status = AssetStatus.NEW
    asset.status_before_missing = None
    asset.missing_since = None


async def tidy_sealed_earlier(db: AsyncSession) -> None:
    """At start: files sealed or restored by an earlier version of the app."""
    holds_something = or_(
        Asset.extracted_text_preview.is_not(None),
        Asset.summary.is_not(None),
        Asset.embedding.is_not(None),
        Asset.thumbnail_path.is_not(None),
        Asset.reader_version.is_not(None),
        exists().where(AssetChunk.asset_id == Asset.id),
    )
    sealed = select(VaultItem.asset_id).where(
        VaultItem.status == VaultItemStatus.SEALED, VaultItem.asset_id.is_not(None)
    )
    for asset in await db.scalars(
        select(Asset).where(
            Asset.status == AssetStatus.ARCHIVED, Asset.id.in_(sealed), holds_something
        )
    ):
        await forget_content(db, asset)
    restored = select(VaultItem.asset_id).where(
        VaultItem.status == VaultItemStatus.RESTORED, VaultItem.asset_id.is_not(None)
    )
    for asset in await db.scalars(
        select(Asset).where(
            Asset.status == AssetStatus.ARCHIVED,
            Asset.id.in_(restored),
            Asset.id.not_in(sealed),
        )
    ):
        if openable_path(asset.full_path).is_file():
            bring_back(asset)
    await db.commit()
