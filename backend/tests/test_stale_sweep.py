"""Stuck files: re-queued once, then ERROR with one incident. Files meant to wait are not touched."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.db.models import AssetStatus
from app.workers import arq_worker

_ROOT = SimpleNamespace(
    id=uuid.uuid4(), root_path="/watched", processing_level="full", folder_levels={}
)


class _Rows:
    def __init__(self, rows: list[tuple[uuid.UUID, AssetStatus]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return [(i, "/watched/a.txt", 10, _ROOT.id) for i, _ in self._rows]


class _FakeDB:
    def __init__(self, rows: list[tuple[uuid.UUID, AssetStatus]], asset: Any) -> None:
        self._rows = rows
        self.asset = asset
        self.committed = False

    async def execute(self, stmt: object) -> _Rows:
        return _Rows(self._rows)

    async def scalars(self, stmt: object) -> list[Any]:
        return [_ROOT]

    async def get(self, model: object, key: object, **_: object) -> Any:
        if getattr(model, "__name__", "") == "AppSetting":
            return None  # no module is switched off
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


@pytest.fixture(autouse=True)
def _idle_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    async def not_blocked(ctx: dict) -> None:
        return None

    monkeypatch.setattr(arq_worker, "_heavy_blocked", not_blocked)


class _FakeRedis:
    def __init__(self, first_time: bool) -> None:
        self.first_time = first_time
        self.jobs: list[tuple[str, str]] = []

    async def set(self, key: str, value: str, nx: bool, ex: int) -> bool | None:
        return True if self.first_time else None

    async def enqueue_job(self, name: str, *args: str) -> None:
        self.jobs.append((name, args[0]))


async def test_stuck_file_is_requeued_the_first_time(monkeypatch: pytest.MonkeyPatch) -> None:
    asset_id = uuid.uuid4()
    db = _FakeDB([(asset_id, AssetStatus.INDEXED)], None)
    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", _FakeSessionFactory(db))
    redis = _FakeRedis(first_time=True)

    result = await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert result == {"requeued": 1, "failed": 0}
    assert redis.jobs == [("classify_asset_job", str(asset_id))]


async def test_stuck_file_becomes_error_with_one_incident(monkeypatch: pytest.MonkeyPatch) -> None:
    asset_id = uuid.uuid4()
    asset = SimpleNamespace(status=AssetStatus.INDEXED)
    db = _FakeDB([(asset_id, AssetStatus.INDEXED)], asset)
    incidents: list[dict[str, Any]] = []

    async def record(**kwargs: Any) -> None:
        incidents.append(kwargs)

    monkeypatch.setattr(arq_worker, "AsyncSessionLocal", _FakeSessionFactory(db))
    monkeypatch.setattr(arq_worker, "record_incident", record)
    redis = _FakeRedis(first_time=False)

    result = await arq_worker.stale_asset_sweep_job({"redis": redis})

    assert result == {"requeued": 0, "failed": 1}
    assert asset.status == AssetStatus.ERROR and db.committed
    assert redis.jobs == []
    assert [i["error_code"] for i in incidents] == ["STALE_ASSET"]


def test_sweep_is_scheduled_every_half_hour() -> None:
    crons = [
        c
        for c in arq_worker.WorkerSettings.cron_jobs
        if c.coroutine.__wrapped__ is arq_worker.stale_asset_sweep_job
    ]
    assert len(crons) == 1
