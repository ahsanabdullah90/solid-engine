"""Outages: one incident when a dependency's breaker opens; a recovery closes it again."""

from __future__ import annotations

from typing import Any

import pytest

from app.services import event_bus, incidents


@pytest.fixture(autouse=True)
def _fresh_breakers() -> None:
    incidents.circuit_breakers.reset()


async def test_one_incident_per_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> None:
        recorded.append(kwargs)

    monkeypatch.setattr(incidents, "record_incident", record)
    for _ in range(10):
        await incidents.report_outage("postgres", "worker", RuntimeError("down"))

    assert [r["error_code"] for r in recorded] == ["POSTGRES_OUTAGE"]
    assert recorded[0]["severity"] == incidents.IncidentSeverity.CRITICAL


async def test_recovery_allows_a_new_incident_later(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> None:
        recorded.append(kwargs)

    monkeypatch.setattr(incidents, "record_incident", record)
    for _ in range(3):
        await incidents.report_outage("redis", "api", RuntimeError("down"))
    incidents.report_recovery("redis")
    for _ in range(3):
        await incidents.report_outage("redis", "api", RuntimeError("down again"))

    assert len(recorded) == 2


async def test_gpu_ocr_is_skipped_while_its_breaker_is_open() -> None:
    from app.workers.gpu_service import gpu_manager

    for _ in range(incidents.circuit_breakers.failure_threshold):
        incidents.circuit_breakers.record_failure("gpu")
    assert incidents.circuit_breakers.is_open("gpu")
    assert await gpu_manager.run_docling_ocr("C:/does/not/exist.pdf") == ""


async def test_redis_failure_on_publish_is_counted_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenRedis:
        @staticmethod
        def from_url(*args: Any, **kwargs: Any) -> None:
            raise ConnectionError("no redis")

    recorded: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> None:
        recorded.append(kwargs)

    monkeypatch.setattr(event_bus, "Redis", BrokenRedis)
    monkeypatch.setattr(incidents, "record_incident", record)
    for _ in range(5):
        await event_bus.publish_event("TEST", "title")

    assert [r["error_code"] for r in recorded] == ["REDIS_OUTAGE"]
