from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from redis.asyncio import Redis

from app.config import settings

logger = logging.getLogger("solid_engine.events")
EVENT_CHANNEL = "solid_engine:events"


def build_event_payload(
    event_type: str,
    title: str,
    detail: str = "",
    *,
    severity: str = "info",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a normalized event dictionary for Redis Pub/Sub and WebSocket clients."""
    return {
        "id": str(uuid.uuid4()),
        "type": event_type,
        "severity": severity,  # "info" | "success" | "warning" | "error"
        "title": title,
        "detail": detail,
        "payload": payload or {},
        "timestamp": datetime.now(UTC).isoformat(),
    }


async def publish_event(
    event_type: str,
    title: str,
    detail: str = "",
    *,
    severity: str = "info",
    payload: dict[str, Any] | None = None,
) -> None:
    """Publish a live event from any process (FastAPI, ARQ worker, watcher, or LangGraph)."""
    event = build_event_payload(event_type, title, detail, severity=severity, payload=payload)
    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        await client.publish(EVENT_CHANNEL, json.dumps(event))
        await client.aclose()
    except Exception as exc:
        logger.debug("Event publish skipped (%s): %s", event_type, exc)
        from app.services.incidents import report_outage

        await report_outage("redis", "api", exc)
        return
    from app.services.incidents import report_recovery

    report_recovery("redis")


async def subscribe_events() -> AsyncGenerator[str, None]:
    """Yield raw JSON event strings from Redis Pub/Sub for WebSocket streaming."""
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    pubsub = client.pubsub()
    await pubsub.subscribe(EVENT_CHANNEL)
    try:
        async for message in pubsub.listen():
            if message.get("type") == "message" and isinstance(message.get("data"), str):
                yield message["data"]
    finally:
        await pubsub.unsubscribe(EVENT_CHANNEL)
        await pubsub.aclose()
        await client.aclose()
