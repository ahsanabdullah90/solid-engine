"""Old approvals also expire on a PC that is switched off at 04:15."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.workers import arq_worker


def test_a_missed_expiry_run_is_caught_up() -> None:
    morning = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    assert "expire_proposals_job" in arq_worker.daily_jobs_due(morning, {})
    ran = {"expire_proposals_job": datetime(2026, 12, 27, 4, 15, tzinfo=UTC)}
    assert "expire_proposals_job" not in arq_worker.daily_jobs_due(morning, ran)


def test_expiry_is_not_due_before_its_time() -> None:
    early = datetime(2026, 12, 27, 4, 0, tzinfo=UTC)
    assert "expire_proposals_job" not in arq_worker.daily_jobs_due(early, {})


async def test_the_expiry_job_records_that_it_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeDB:
        async def scalars(self, stmt: object) -> Any:
            return SimpleNamespace(all=lambda: [])

        async def commit(self) -> None:
            return None

    class Session:
        async def __aenter__(self) -> FakeDB:
            return FakeDB()

        async def __aexit__(self, *exc: object) -> None:
            return None

    keys: list[str] = []

    class Redis:
        async def set(self, key: str, value: str) -> None:
            keys.append(key)

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", Session)
    await arq_worker.expire_proposals_job({"redis": Redis()})
    assert keys == ["solid_engine:daily_ran:expire_proposals_job"]
