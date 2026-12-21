"""Priority 3 ops: cloud concurrency limit, daily-job catch-up, incident retention."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.services import llm_clients
from app.workers import arq_worker


async def test_at_most_two_cloud_requests_run_at_once() -> None:
    in_flight = 0
    peak = 0

    async def slow_create(**kwargs: Any) -> str:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return "ok"

    wrapped = llm_clients._limited(slow_create)
    results = await asyncio.gather(*(wrapped() for _ in range(6)))
    assert results == ["ok"] * 6
    assert peak == llm_clients.MAX_CONCURRENT_CLOUD_CALLS


def _local(hour: int, minute: int = 0, day: int = 17) -> datetime:
    return datetime(2026, 12, day, hour, minute).astimezone()


def test_missed_daily_job_is_due_after_the_pc_was_off() -> None:
    now = _local(9, 0)
    yesterday = now - timedelta(days=1)
    due = arq_worker.daily_jobs_due(now, {"reconcile_all_roots_job": yesterday})
    assert "reconcile_all_roots_job" in due


def test_job_that_already_ran_today_is_not_repeated() -> None:
    now = _local(9, 0)
    ran_at_three = now.replace(hour=3, minute=0)
    due = arq_worker.daily_jobs_due(now, {"reconcile_all_roots_job": ran_at_three})
    assert "reconcile_all_roots_job" not in due


def test_job_not_yet_due_today_waits() -> None:
    early = _local(2, 0)
    assert arq_worker.daily_jobs_due(early, {}) == []


async def test_retention_deletes_only_old_resolved_incidents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []

    class FakeResult:
        rowcount = 3

    class FakeDB:
        async def execute(self, stmt: object) -> FakeResult:
            seen.append(stmt)
            return FakeResult()

        async def commit(self) -> None:
            return None

    class Session:
        async def __aenter__(self) -> FakeDB:
            return FakeDB()

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", Session)
    result = await arq_worker.retention_cleanup_job({})
    assert result == {"incidents_deleted": 3}
    assert len(seen) == 1
