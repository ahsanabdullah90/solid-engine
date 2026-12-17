"""The dashboard's Stop button asks the launcher to shut the app down."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.main import app

HEADER = {"X-Solid-Confirm": "stop"}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers={"X-Solid-Request": "1"},
    )


async def test_stop_writes_the_file_the_launcher_waits_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop_file = tmp_path / "stop.request"
    monkeypatch.setattr(settings, "solid_stop_file", str(stop_file))
    async with _client() as client:
        assert (await client.get("/api/system/stop")).json() == {"available": True}
        # Without the header another website could not be told apart from the dashboard.
        assert (await client.post("/api/system/stop")).status_code == 422
        assert not stop_file.exists()
        assert (await client.post("/api/system/stop", headers=HEADER)).status_code == 202
    assert stop_file.exists()


async def test_stop_is_unavailable_without_the_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "solid_stop_file", None)
    async with _client() as client:
        assert (await client.get("/api/system/stop")).json() == {"available": False}
        assert (await client.post("/api/system/stop", headers=HEADER)).status_code == 409
