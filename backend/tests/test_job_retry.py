"""A failed queued job is retried with backoff, then the asset goes to ERROR with one incident."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from arq.worker import Retry

from app.services.incidents import circuit_breakers
from app.workers import arq_worker


@pytest.fixture(autouse=True)
def _closed_breakers() -> None:
    circuit_breakers.reset()


class _FakeDB:
    def __init__(self, asset: Any) -> None:
        self.asset = asset
        self.committed = False

    async def get(self, model: object, key: object) -> Any:
        return self.asset

    async def commit(self) -> None:
        self.committed = True


class _FakeSessionFactory:
    def __init__(self, db: _FakeDB) -> None:
        self.db = db

    def __call__(self) -> _FakeSessionFactory:
        return self

    async def __aenter__(self) -> _FakeDB:
        return self.db

    async def __aexit__(self, *exc: object) -> None:
        return None


async def test_first_and_second_failures_are_retried_with_backoff() -> None:
    exc = RuntimeError("boom")
    with pytest.raises(Retry) as first:
        await arq_worker._handle_terminal_job_failure(
            {"job_try": 1}, "classify_asset_job", None, exc
        )
    assert first.value.defer_score == 30_000

    with pytest.raises(Retry) as second:
        await arq_worker._handle_terminal_job_failure(
            {"job_try": 2}, "classify_asset_job", None, exc
        )
    assert second.value.defer_score == 120_000


async def test_database_outage_defers_the_job_instead_of_failing_the_file() -> None:
    from sqlalchemy.exc import OperationalError

    from app.services.incidents import circuit_breakers

    circuit_breakers.reset()
    for _ in range(circuit_breakers.failure_threshold - 1):
        circuit_breakers.record_failure("postgres")

    class FakeRedis:
        def __init__(self) -> None:
            self.queued: list[tuple] = []

        async def enqueue_job(self, name: str, *args: Any, **kwargs: Any) -> None:
            self.queued.append((name, args, kwargs))

    redis = FakeRedis()
    exc = OperationalError("select 1", {}, Exception("db down"))
    result = await arq_worker._handle_terminal_job_failure(
        {"job_try": 1, "redis": redis}, "classify_asset_job", "asset-1", exc
    )
    assert result["status"] == "deferred"
    assert redis.queued[0][0] == "classify_asset_job"
    assert redis.queued[0][2] == {"_defer_by": 60}
    circuit_breakers.reset()


async def test_last_failure_marks_the_asset_error_and_records_one_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asset = SimpleNamespace(status="INDEXED")
    db = _FakeDB(asset)
    incidents: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> None:
        incidents.append(kwargs)

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", _FakeSessionFactory(db))
    monkeypatch.setattr(arq_worker, "record_incident", record)

    import uuid

    asset_id = str(uuid.uuid4())
    db.asset = SimpleNamespace(status="INDEXED")
    result = await arq_worker._handle_terminal_job_failure(
        {"job_try": arq_worker.WorkerSettings.max_tries},
        "classify_asset_job",
        asset_id,
        RuntimeError("boom"),
    )
    assert result["error_code"] == "ARQ_MAX_RETRIES"
    assert db.asset.status == arq_worker.AssetStatus.ERROR
    assert db.committed
    assert len(incidents) == 1
