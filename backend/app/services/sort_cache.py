"""Remembers AI sorting answers in Redis so the same file is never sent to a model twice.

Keyed by the file's content hash and the projects/categories on offer. Redis being down, or a
file without a hash, silently means "no cache": sorting works exactly as before.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from redis.asyncio import Redis

from app.config import settings

logger = logging.getLogger("solid_engine.sort_cache")

CACHE_TTL_SECONDS = 30 * 24 * 3600
CACHEABLE_METHODS = ("deepseek", "claude", "local_ai")


def cache_key(sha256: str, fingerprint: str) -> str:
    return f"solid_engine:sortcache:v1:{sha256}:{fingerprint}"


async def get_cached(sha256: str | None, fingerprint: str) -> dict[str, Any] | None:
    """``{"classification": {...}, "method": "..."}`` or None."""
    if not sha256:
        return None
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            raw = await client.get(cache_key(sha256, fingerprint))
        finally:
            await client.aclose()
        if not raw:
            return None
        data = json.loads(raw)
    except Exception as exc:
        logger.debug("Sort cache read skipped: %s", exc)
        return None
    if (
        isinstance(data, dict)
        and isinstance(data.get("classification"), dict)
        and data.get("method") in CACHEABLE_METHODS
    ):
        return data
    return None


async def put_cached(
    sha256: str | None, fingerprint: str, classification: dict[str, Any], method: str
) -> None:
    if not sha256 or method not in CACHEABLE_METHODS:
        return
    # An unreadable reply comes back as NONE with confidence 0.0: don't remember it for a month.
    if classification.get("target_type") == "NONE" and not classification.get("confidence"):
        return
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            await client.set(
                cache_key(sha256, fingerprint),
                json.dumps({"classification": classification, "method": method}),
                ex=CACHE_TTL_SECONDS,
            )
        finally:
            await client.aclose()
    except Exception as exc:
        logger.debug("Sort cache write skipped: %s", exc)
