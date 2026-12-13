"""Remembers project-chat AI answers in Redis for a day so the same question is not paid for twice.

The key covers the question, the scope, the chosen provider and the exact passages sent (ids plus
sha256 of their text), so a changed file never returns an old answer. Redis being down silently
means "no cache". Only AI answers are stored, never the passages fallback.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from redis.asyncio import Redis

from app.config import settings

logger = logging.getLogger("solid_engine.chat_cache")

CACHE_TTL_SECONDS = 24 * 3600
CACHEABLE_METHODS = ("local_ai", "claude", "deepseek")


def cache_key(
    question: str,
    scope_type: str | None,
    scope_id: str | None,
    provider: str,
    passages: list[tuple[str, str]],
) -> str:
    """Stable key from the normalized question, scope, provider and (id, text-sha256) passages."""
    normalized = " ".join(question.lower().split())
    material = json.dumps([normalized, scope_type, scope_id, provider, passages])
    return "solid_engine:chatcache:v1:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


async def get_cached(key: str) -> dict[str, Any] | None:
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            raw = await client.get(key)
        finally:
            await client.aclose()
        if not raw:
            return None
        data = json.loads(raw)
    except Exception as exc:
        logger.debug("Chat cache read skipped: %s", exc)
        return None
    if (
        isinstance(data, dict)
        and isinstance(data.get("answer"), str)
        and data.get("method") in CACHEABLE_METHODS
    ):
        return data
    return None


async def put_cached(key: str, value: dict[str, Any]) -> None:
    if value.get("method") not in CACHEABLE_METHODS or not value.get("answer"):
        return
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            await client.set(key, json.dumps(value), ex=CACHE_TTL_SECONDS)
        finally:
            await client.aclose()
    except Exception as exc:
        logger.debug("Chat cache write skipped: %s", exc)
