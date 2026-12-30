"""Remove what was taken from a file that is sealed in the vault or purged.

The file's name, its record and the audit entries stay. Text, search numbers, summary, tags,
the expiry passage, the thumbnail, stopped sorting runs and cached AI answers go: without this a
sealed file's words could still be found by search and sent with a chat question.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from redis.asyncio import Redis
from sqlalchemy import delete, exists, func, null, or_, select, text, update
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
from app.db.models_system import ConversationTurn
from app.db.models_vault import VaultItem, VaultItemStatus
from app.db.session import AsyncSessionLocal
from app.services.asset_files import openable_path
from app.services.extractors import stored_thumbnail

logger = logging.getLogger("solid_engine.forget")

_CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


def _remove_thumbnail(asset_id: uuid.UUID, recorded: str | None) -> None:
    # Named by the file's id: also the one a job made a moment ago and has not recorded.
    name = f"{asset_id}.png"
    for thumbnail in (stored_thumbnail(recorded), Path(settings.thumbnail_cache_dir) / name):
        if thumbnail is not None and thumbnail.name == name:
            try:
                thumbnail.unlink(missing_ok=True)  # the app's own picture, never the file
            except OSError as exc:  # the nightly cleanup takes a picture of an archived file
                logger.warning("A thumbnail could not be removed (%s).", type(exc).__name__)


async def forget_content(db: AsyncSession, asset: Asset) -> None:
    """Remove everything taken from the file. Does not commit."""
    # One statement, whatever this session had loaded: a job may have written since. It also
    # takes the row's lock, so a job storing this file finishes first or finds it gone.
    await db.flush()
    await db.execute(
        update(Asset)
        .where(Asset.id == asset.id)
        .values(
            thumbnail_path=None,
            summary=None,
            extracted_text_preview=None,
            embedding=null(),
            embedding_model=None,
            tags=[],
            text_source=None,
            text_sha256=None,
            photo_facts=None,
            # No current reading: a file that comes back is read again.
            reader_version=None,
            read_sha256=None,
        )
    )
    await db.execute(delete(AssetChunk).where(AssetChunk.asset_id == asset.id))
    _remove_thumbnail(asset.id, asset.thumbnail_path)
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
    await _forget_kept_answers(db, asset.id)
    await _forget_cached_answers(asset.sha256)


async def _forget_sorting_runs(db: AsyncSession, asset_id: uuid.UUID) -> None:
    for table in _CHECKPOINT_TABLES:
        if await db.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}):
            await db.execute(
                text(f"DELETE FROM {table} WHERE thread_id LIKE :run"),  # noqa: S608 - fixed names
                {"run": f"asset-{asset_id}-%"},
            )


async def _forget_kept_answers(db: AsyncSession, asset_id: uuid.UUID) -> None:
    """In kept chats: from the first answer that used the file on, as later ones may repeat it.
    The owner's own questions stay."""
    used = await db.execute(
        select(ConversationTurn.conversation_id, func.min(ConversationTurn.position))
        .where(ConversationTurn.asset_ids.contains([str(asset_id)]))
        .group_by(ConversationTurn.conversation_id)
    )
    for conversation_id, first in used.all():
        await db.execute(
            update(ConversationTurn)
            .where(
                ConversationTurn.conversation_id == conversation_id,
                ConversationTurn.position >= first,
            )
            .values(answer="", citations=[], note=None, forgotten=True)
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


async def gone_meanwhile(db: AsyncSession, asset_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Which of these files were sealed, purged or set aside while a job was at work on them.

    Call before the job writes anything of them: the rows stay locked until the job commits, so
    a seal that comes now waits and then removes what was stored.
    """
    with db.no_autoflush:  # the job's own unsaved changes must not answer for the file
        rows = await db.execute(
            select(Asset.id, Asset.status).where(Asset.id.in_(asset_ids)).with_for_update()
        )
        return {
            row.id for row in rows if row.status in (AssetStatus.ARCHIVED, AssetStatus.QUARANTINED)
        }


async def forget_if_archived(asset_id: uuid.UUID) -> None:
    """After a job or a sorting run: remove what it left behind of a file sealed meanwhile."""
    try:
        async with AsyncSessionLocal() as db:
            asset = await db.get(Asset, asset_id, with_for_update=True)
            if asset is None or asset.status != AssetStatus.ARCHIVED:
                return
            damaged = select(VaultItem.id).where(
                VaultItem.asset_id == asset_id, VaultItem.status == VaultItemStatus.ERROR
            )
            if await db.scalar(damaged.limit(1)):
                return  # the app's text may help to recognise what was damaged
            await forget_content(db, asset)
            await db.commit()
    except Exception as exc:  # never turns a finished job into a failed one
        logger.warning("A sealed file could not be tidied (%s).", type(exc).__name__)


def bring_back(asset: Asset) -> None:
    """A restored file is where it was: it is a new file again and is read again."""
    asset.status = AssetStatus.NEW
    asset.status_before_missing = None
    asset.missing_since = None


async def tidy_sealed_earlier(db: AsyncSession) -> None:
    """At start: files sealed, purged or restored by an earlier version of the app.

    One file that cannot be done is left for the next start and never stops this one.
    """
    holds_something = or_(
        Asset.extracted_text_preview.is_not(None),
        Asset.summary.is_not(None),
        Asset.embedding.is_not(None),
        Asset.thumbnail_path.is_not(None),
        Asset.reader_version.is_not(None),
        exists().where(AssetChunk.asset_id == Asset.id),
    )

    def vaulted(status: VaultItemStatus | None = None):
        items = select(VaultItem.asset_id).where(VaultItem.asset_id.is_not(None))
        return items if status is None else items.where(VaultItem.status == status)

    archived = select(Asset.id).where(Asset.status == AssetStatus.ARCHIVED)
    sealed = list(
        await db.scalars(
            archived.where(Asset.id.in_(vaulted(VaultItemStatus.SEALED)), holds_something)
        )
    )
    purged = list(await db.scalars(archived.where(Asset.id.not_in(vaulted()), holds_something)))
    restored = list(
        await db.scalars(
            archived.where(
                Asset.id.in_(vaulted(VaultItemStatus.RESTORED)),
                Asset.id.not_in(vaulted(VaultItemStatus.SEALED)),
            )
        )
    )
    for asset_id in [*sealed, *purged, *restored]:
        try:
            asset = await db.get(Asset, asset_id)
            if asset is None:
                continue
            there = openable_path(asset.full_path).is_file()
            if asset_id in restored:
                if there:
                    bring_back(asset)
            elif asset_id in sealed or not there:
                await forget_content(db, asset)
            await db.commit()
        except Exception as exc:
            logger.warning("A sealed file could not be tidied (%s).", type(exc).__name__)
            await db.rollback()
