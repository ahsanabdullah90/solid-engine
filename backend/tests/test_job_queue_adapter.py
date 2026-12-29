"""The job queue adapter: what it sends, that it closes, and that nothing else opens the queue."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import job_queue

APP = Path(__file__).resolve().parents[1] / "app"
# Names that open or configure a queue connection. The worker keeps `cron` and `Retry`.
QUEUE_NAMES = {"create_pool", "RedisSettings", "ArqRedis", "Job"}


class FakePool:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[str, tuple[str, ...]]] = []
        self.closed = 0

    async def enqueue_job(self, job: str, *args: str) -> SimpleNamespace:
        if self.fail:
            raise ConnectionError("send failed")
        self.sent.append((job, args))
        return SimpleNamespace(job_id="job-1")

    async def aclose(self) -> None:
        self.closed += 1


def _use(monkeypatch: pytest.MonkeyPatch, pool: FakePool) -> None:
    async def fake_create_pool(_settings: object, *, expires_extra_ms: int) -> FakePool:
        assert expires_extra_ms == job_queue.KEEP_WAITING_MS
        return pool

    monkeypatch.setattr(job_queue, "create_pool", fake_create_pool)


@pytest.mark.asyncio
async def test_enqueue_sends_the_job_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    _use(monkeypatch, pool)
    assert await job_queue.enqueue("classify_asset_job", "abc") == "job-1"
    assert pool.sent == [("classify_asset_job", ("abc",))]
    assert pool.closed == 1


@pytest.mark.asyncio
async def test_enqueue_closes_and_raises_when_sending_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = FakePool(fail=True)
    _use(monkeypatch, pool)
    with pytest.raises(ConnectionError):
        await job_queue.enqueue("read_new_files_job")
    assert pool.closed == 1


def _opens_the_queue(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] == "arq" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "arq":
            if any(alias.name in QUEUE_NAMES for alias in node.names):
                return True
    return False


def test_only_the_adapter_opens_a_queue_connection() -> None:
    offenders = [
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if path != APP / "services" / "job_queue.py"
        and _opens_the_queue(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
