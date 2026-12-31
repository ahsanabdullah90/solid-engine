"""Priority 3 ops: cloud concurrency limit, daily-job catch-up, history cleanup."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.services import cloud_door, retention
from app.services.privacy import GateAnswer
from app.workers import arq_worker


@pytest.mark.usefixtures("free_to_spend")
async def test_at_most_two_cloud_requests_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    in_flight = 0
    peak = 0

    async def slow_create(**kwargs: Any) -> str:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return "ok"

    library = SimpleNamespace(messages=SimpleNamespace(create=slow_create))
    monkeypatch.setattr(cloud_door, "AsyncAnthropic", lambda **_: library)
    monkeypatch.setattr(cloud_door, "_slots", {})
    request = {"model": "claude-haiku-5-5", "max_tokens": 1, "messages": []}
    results = await asyncio.gather(
        *(
            cloud_door.send(
                "claude",
                answer=GateAnswer(private=False),
                purpose="sorting",
                files=[],
                about=[],
                request=request,
            )
            for _ in range(6)
        )
    )
    assert results == ["ok"] * 6
    assert peak == cloud_door.MAX_CONCURRENT_CLOUD_CALLS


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


async def test_a_failed_cleanup_step_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incidents: list[dict[str, Any]] = []
    ran: list[str] = []

    class Session:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            return None

    class Redis:
        async def set(self, key: str, value: str) -> None:
            ran.append(key)

    async def broken(db: object) -> int:
        raise RuntimeError("boom")

    async def works(db: object) -> int:
        return 3

    async def record(**kwargs: Any) -> None:
        incidents.append(kwargs)

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", Session)
    monkeypatch.setattr(arq_worker, "RETENTION_STEPS", {"first": broken, "second": works})
    monkeypatch.setattr(arq_worker, "record_incident", record)
    assert await arq_worker.retention_cleanup_job({"redis": Redis()}) == {"second": 3}
    assert ran == ["solid_engine:daily_ran:retention_cleanup_job"]
    assert [i["error_code"] for i in incidents] == ["RETENTION_CLEANUP_FAILED"]


def test_only_whole_months_older_than_a_year_are_summarised() -> None:
    cutoff = retention.usage_detail_cutoff(datetime(2026, 12, 26, 5, 10, tzinfo=UTC))
    assert cutoff == datetime(2025, 12, 1, tzinfo=UTC)


def test_only_files_named_like_thumbnails_are_listed(tmp_path: Path) -> None:
    ours = uuid.uuid4()
    (tmp_path / f"{ours}.png").write_bytes(b"x")
    (tmp_path / f"{uuid.uuid4()}.jpg").write_bytes(b"x")
    (tmp_path / f"{uuid.uuid4().hex}.png").write_bytes(b"x")
    (tmp_path / "holiday.png").write_bytes(b"x")
    (tmp_path / f"{uuid.uuid4()}.png").mkdir()
    assert list(retention._thumbnail_files(tmp_path)) == [ours]
    assert retention._thumbnail_files(tmp_path / "none") == {}
