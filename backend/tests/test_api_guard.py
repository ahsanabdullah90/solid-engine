"""Local API guard: only this computer's hosts, and change requests only from the Control Center."""

from __future__ import annotations

import httpx
import pytest

from app.main import app


@pytest.fixture
def transport() -> httpx.ASGITransport:
    return httpx.ASGITransport(app=app)


async def test_foreign_host_is_refused(transport: httpx.ASGITransport) -> None:
    async with httpx.AsyncClient(transport=transport, base_url="http://evil.example") as c:
        res = await c.get("/openapi.json")
    assert res.status_code == 400


async def test_local_host_reads_without_the_header(transport: httpx.ASGITransport) -> None:
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        res = await c.get("/openapi.json")
    assert res.status_code == 200


async def test_change_request_without_header_is_refused(transport: httpx.ASGITransport) -> None:
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        res = await c.post("/api/roots", json={})
    assert res.status_code == 403


async def test_change_request_with_header_passes_the_guard(transport: httpx.ASGITransport) -> None:
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as c:
        res = await c.post("/api/no-such-route", json={})
    assert res.status_code == 404
