"""The live-events WebSocket refuses pages from other sites (they could read file paths)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app


def test_foreign_origin_is_refused() -> None:
    client = TestClient(app, base_url="http://localhost")
    with (
        pytest.raises(Exception),  # noqa: B017 - the refusal is a denial response, not a socket
        client.websocket_connect("/ws/events", headers={"origin": "http://evil.example"}),
    ):
        pass
