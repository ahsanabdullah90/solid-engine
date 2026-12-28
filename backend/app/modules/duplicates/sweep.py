from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, tuple_

from app.config import settings
from app.db.models import Asset, AssetStatus
from app.db.session import AsyncSessionLocal
from app.modules.duplicates.near import detect_near_image_duplicates, detect_near_text_duplicates
from app.services.workload import WorkLevel

logger = logging.getLogger("solid_engine.duplicate_sweep")

CURSOR_KEY = "solid:duplicate_sweep:cursor"
SWEEP_STATUSES = [AssetStatus.INDEXED, AssetStatus.LINKED, AssetStatus.INBOX]  # NEW = not read yet


def _load_cursor(raw: bytes | str | None, model: str | None) -> tuple[datetime, uuid.UUID] | None:
    """Saved position, or None (start over) when there is none or the search model changed."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if data.get("model") != model:
            return None
        return datetime.fromisoformat(data["created_at"]), uuid.UUID(data["asset_id"])
    except (ValueError, KeyError, TypeError):
        return None


async def _save_cursor(redis: Any, model: str | None, key: tuple[datetime, uuid.UUID]) -> None:
    payload = {
        "model": model,
        "created_at": key[0].isoformat(),
        "asset_id": str(key[1]),
    }
    await redis.set(CURSOR_KEY, json.dumps(payload))


async def run_duplicate_sweep(
    redis: Any,
    *,
    model: str | None,
    blocked: Callable[[], Awaitable[str | None]],
    batch: int | None = None,
    budget_seconds: float | None = None,
) -> dict[str, Any]:
    """Compare older files for similar text and photos, oldest first, within a time budget.

    The position and the search model are kept in Redis, so a changed model restarts the sweep
    and an interrupted run continues where it stopped. Each batch re-checks ``blocked``.
    """
    size = batch or settings.duplicate_sweep_batch
    budget = settings.duplicate_sweep_budget_seconds if budget_seconds is None else budget_seconds
    started = time.monotonic()
    cursor = _load_cursor(await redis.get(CURSOR_KEY), model)
    checked = found = batches = 0
    stop: str | None = None

    while time.monotonic() - started < budget:
        if batches and (reason := await blocked()):
            stop = reason
            break
        async with AsyncSessionLocal() as db:
            query = select(Asset).where(
                Asset.status.in_(SWEEP_STATUSES),
                or_(Asset.work_level.is_(None), Asset.work_level != WorkLevel.LIST.value),
                or_(Asset.extracted_text_preview.is_not(None), Asset.perceptual_hash.is_not(None)),
            )
            if cursor is not None:
                query = query.where(tuple_(Asset.created_at, Asset.id) > tuple_(*cursor))
            query = query.order_by(Asset.created_at.asc(), Asset.id.asc()).limit(size)
            assets = list((await db.scalars(query)).all())
            if not assets:
                stop = "done"
                break
            keys = [(a.created_at, a.id) for a in assets]  # read before any commit expires them
            for asset, key in zip(assets, keys, strict=True):
                try:
                    if asset.extracted_text_preview and await detect_near_text_duplicates(
                        db, asset
                    ):
                        found += 1
                    if asset.perceptual_hash and await detect_near_image_duplicates(db, asset):
                        found += 1
                except Exception:
                    logger.warning("Duplicate sweep skipped %s", key[1], exc_info=True)
                    await db.rollback()
                checked += 1
                cursor = key
                if time.monotonic() - started >= budget:
                    stop = "budget"
                    break
            batches += 1
            await _save_cursor(redis, model, cursor)
        if stop:
            break

    return {
        "status": "ok",
        "checked": checked,
        "groups": found,
        "stopped": stop or "budget",
        "at": datetime.now(UTC).isoformat(),
    }


__all__ = ["CURSOR_KEY", "run_duplicate_sweep"]
