"""Nightly cleanup of the app's own history: incidents, usage details, thumbnails, sorting checkpoints.

Nothing here touches a user's file. The audit log is never cleaned, and must not be: some of its
entries carry what has to stay true of a file for good.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Asset, AssetStatus, WatchedRoot
from app.db.models_incidents import SystemIncident

logger = logging.getLogger("solid_engine.retention")

DELETE_BATCH = 500
CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


async def delete_old_incidents(db: AsyncSession) -> int:
    """Delete resolved incidents older than INCIDENT_RETENTION_DAYS."""
    cutoff = datetime.now(UTC) - timedelta(days=settings.incident_retention_days)
    result = await db.execute(
        delete(SystemIncident).where(
            SystemIncident.resolved_at.is_not(None), SystemIncident.resolved_at < cutoff
        )
    )
    await db.commit()
    return result.rowcount


def usage_detail_cutoff(now: datetime) -> datetime:
    """Start of the oldest month that keeps its single rows, so only whole months are summarised."""
    oldest = now.astimezone(UTC) - timedelta(days=settings.usage_detail_retention_days)
    return oldest.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


# One statement, so a crash can neither lose a cost nor count it twice.
_SUMMARISE_USAGE = text("""
    WITH old AS (
        DELETE FROM api_usage_logs WHERE created_at < :cutoff
        RETURNING created_at, provider, model, input_tokens, output_tokens, estimated_cost_usd
    ), summary AS (
        INSERT INTO api_usage_monthly
            (month, provider, model, calls, input_tokens, output_tokens, estimated_cost_usd)
        SELECT date_trunc('month', created_at AT TIME ZONE 'UTC')::date, provider, model,
               count(*), sum(input_tokens), sum(output_tokens), sum(estimated_cost_usd)
        FROM old GROUP BY 1, 2, 3
        ON CONFLICT (month, provider, model) DO UPDATE SET
            calls = api_usage_monthly.calls + excluded.calls,
            input_tokens = api_usage_monthly.input_tokens + excluded.input_tokens,
            output_tokens = api_usage_monthly.output_tokens + excluded.output_tokens,
            estimated_cost_usd =
                api_usage_monthly.estimated_cost_usd + excluded.estimated_cost_usd
    )
    SELECT count(*) FROM old
""")


async def summarise_old_usage(db: AsyncSession) -> int:
    """Turn cloud calls older than USAGE_DETAIL_RETENTION_DAYS into one row per month and model."""
    count = await db.scalar(_SUMMARISE_USAGE, {"cutoff": usage_detail_cutoff(datetime.now(UTC))})
    await db.commit()
    return int(count or 0)


def _thumbnail_files(cache_dir: Path) -> dict[uuid.UUID, Path]:
    """The app's own thumbnails, named `<asset id>.png`; anything else in the folder is ignored."""
    found: dict[uuid.UUID, Path] = {}
    if not cache_dir.is_dir():
        return found
    for path in cache_dir.iterdir():
        try:
            asset_id = uuid.UUID(path.stem)
        except ValueError:
            continue
        if path.name == f"{asset_id}.png" and path.is_file() and not path.is_symlink():
            found[asset_id] = path
    return found


def _delete_thumbnails(paths: list[Path]) -> int:
    deleted = 0
    for path in paths:
        try:
            path.unlink()
            deleted += 1
        except OSError as exc:  # in use or already gone: the next night tries again
            logger.debug("Thumbnail %s not removed: %s", path.name, exc)
    return deleted


async def delete_orphan_thumbnails(db: AsyncSession) -> int:
    """Delete thumbnails of files the app no longer has: not in the list any more, or archived.

    Archived means purged or sealed in the vault. A missing file may come back, so it keeps its own.
    """
    cache_dir = Path(settings.thumbnail_cache_dir).expanduser().resolve()
    roots = (await db.scalars(select(WatchedRoot.root_path))).all()
    if any(
        cache_dir.is_relative_to(root) or root.is_relative_to(cache_dir)
        for root in (Path(r).expanduser().resolve() for r in roots)
    ):
        logger.warning("Thumbnail cleanup skipped: the cache folder overlaps a watched folder.")
        return 0
    # Files are listed before the database is asked, so a file added meanwhile is never touched.
    files = await asyncio.to_thread(_thumbnail_files, cache_dir)
    ids = list(files)
    deleted = 0
    for start in range(0, len(ids), DELETE_BATCH):
        batch = ids[start : start + DELETE_BATCH]
        kept = set(
            (
                await db.scalars(
                    select(Asset.id).where(
                        Asset.id.in_(batch), Asset.status != AssetStatus.ARCHIVED
                    )
                )
            ).all()
        )
        orphans = [files[i] for i in batch if i not in kept]
        deleted += await asyncio.to_thread(_delete_thumbnails, orphans)
    return deleted


# A thread is finished when nothing can resume it: no proposal of it is open or being carried out.
_FINISHED_THREADS = text("""
    SELECT c.thread_id FROM checkpoints c
    GROUP BY c.thread_id
    HAVING max((c.checkpoint ->> 'ts')::timestamptz) < :cutoff
       AND NOT EXISTS (
           SELECT 1 FROM action_proposals p
           WHERE p.langgraph_thread_id = c.thread_id
             AND (p.status::text IN ('PROPOSED', 'APPROVED') OR p.decided_at >= :cutoff)
       )
""")


async def delete_finished_checkpoints(db: AsyncSession) -> int:
    """Delete the saved steps of sorting runs that finished over CHECKPOINT_RETENTION_DAYS ago."""
    if await db.scalar(text("SELECT to_regclass('checkpoints')")) is None:
        return 0  # LangGraph creates its tables on the first sort
    cutoff = datetime.now(UTC) - timedelta(days=settings.checkpoint_retention_days)
    threads = list((await db.scalars(_FINISHED_THREADS, {"cutoff": cutoff})).all())
    for start in range(0, len(threads), DELETE_BATCH):
        batch = threads[start : start + DELETE_BATCH]
        for table in CHECKPOINT_TABLES:
            await db.execute(
                text(f"DELETE FROM {table} WHERE thread_id = ANY(:threads)"),  # noqa: S608 - fixed names
                {"threads": batch},
            )
        await db.commit()
    return len(threads)
