from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.event_bus import build_event_payload, subscribe_events

router = APIRouter(tags=["realtime"])

# Only the Control Center may read the live feed (it carries file paths). Browsers send Origin
# on every WebSocket; a page from another site would send its own address here.
CONTROL_CENTER_ORIGINS = {
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
}


@router.websocket("/ws/events")
async def websocket_events(websocket: WebSocket) -> None:
    """Stream live Redis Pub/Sub events to the React Control Center with heartbeat pings."""
    origin = websocket.headers.get("origin")
    if origin is not None and origin not in CONTROL_CENTER_ORIGINS:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    await websocket.send_text(
        json.dumps(
            build_event_payload(
                "CONNECTED",
                "Live feed connected",
                "Streaming indexing, duplicate, and LangGraph proposal events.",
                severity="success",
            )
        )
    )

    async def _forward_redis() -> None:
        async for raw_json in subscribe_events():
            await websocket.send_text(raw_json)

    async def _heartbeat() -> None:
        while True:
            await asyncio.sleep(25)
            await websocket.send_text(json.dumps({"type": "PING"}))

    forward_task = asyncio.create_task(_forward_redis())
    ping_task = asyncio.create_task(_heartbeat())

    try:
        while True:
            # Keep socket open and detect client disconnect
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        forward_task.cancel()
        ping_task.cancel()
