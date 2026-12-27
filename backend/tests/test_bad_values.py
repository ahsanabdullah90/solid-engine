# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""Input the database or the file list cannot take is refused with a reason, not a crash."""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy.exc import DataError
from test_api_routes import client, pytestmark  # noqa: F401

from app import main
from app.db.session import engine


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("POST", "/api/categories", {"name": "a\x00b"}),
        ("POST", "/api/projects", {"name": "a\x00b"}),
        ("POST", "/api/search", {"query": "a\x00b"}),
        ("GET", "/api/cloud/status?remote_name=a%00b", None),
    ],
)
async def test_text_the_database_cannot_store_is_refused(
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
    method: str,
    url: str,
    body: dict[str, Any] | None,
) -> None:
    with caplog.at_level(logging.WARNING, logger="app.main"):
        answer = await client.request(method, url, json=body)
    assert answer.status_code == 422, answer.text
    assert isinstance(answer.json()["detail"], str)
    said = [r.getMessage() for r in caplog.records if r.name == "app.main"]
    assert said == [f"Refused a value the database cannot store: {method} {url.split('?')[0]}"]


@pytest.mark.parametrize(
    ("url", "body"),
    [
        (
            "/api/expiries",
            {"title": "t", "expires_on": "2030-01-01", "reminder_days_before": 10**19},
        ),
        ("/api/expiries", {"title": "t", "expires_on": "2030-01-01", "reminder_days_before": -1}),
        ("/api/rules", {"name": "r", "target_type": "CATEGORY", "priority": 10**19}),
    ],
)
async def test_numbers_out_of_range_are_refused(
    client: httpx.AsyncClient, url: str, body: dict[str, Any]
) -> None:
    body = {**body, "target_id": str(uuid.uuid4())} if url.endswith("rules") else body
    answer = await client.post(url, json=body)
    assert answer.status_code == 422, answer.text
    assert isinstance(answer.json()["detail"], list)


async def test_an_expiry_for_a_file_that_does_not_exist_is_not_found(
    client: httpx.AsyncClient,
) -> None:
    body = {"title": "t", "expires_on": "2030-01-01", "asset_id": str(uuid.uuid4())}
    answer = await client.post("/api/expiries", json=body)
    assert answer.status_code == 404, answer.text


async def test_another_kind_of_data_error_stays_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the database's own "bad value" errors are the caller's mistake."""

    async def keep(**_: Any) -> dict[str, str]:
        return {"id": "x"}

    monkeypatch.setattr(main, "record_incident", keep)
    request = SimpleNamespace(method="GET", url=SimpleNamespace(path="/api/x"), scope={})
    error = DataError("SELECT", {}, ValueError("not from the database"))
    answer = await main.refused_value_handler(request, error)  # type: ignore[arg-type]
    assert answer.status_code == 500
