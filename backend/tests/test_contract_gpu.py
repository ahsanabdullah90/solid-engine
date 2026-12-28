# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""The answers of the AI & GPU screen and the workload panel match their response models."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from contract import assert_answer
from test_contract_quarantine import client  # noqa: F401
from test_contract_quarantine import pytestmark as pytestmark  # needs a database

from app.api.routes_indexing import GpuStatus
from app.api.routes_system import (
    ApiKeysStatus,
    ApiKeyTestResult,
    GpuJobsReport,
    QueueState,
    RuntimeSettings,
    UsageBreakdown,
    VlmStatus,
    WatcherStatus,
)
from app.api.routes_workload import WorkloadStatus
from app.config import settings
from app.db.session import AsyncSessionLocal
from app.services import api_keys, gpu_jobs, job_queue, secret_store
from app.services.cost_guard import record_usage


async def test_the_compute_status_and_the_local_model(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_answer(GpuStatus, (await client.get("/api/gpu/status")).json())

    monkeypatch.setattr(settings, "enable_local_gpu", False)
    off = (await client.get("/api/gpu/vlm")).json()
    assert_answer(VlmStatus, off)
    assert off["disabled"] and "size_vram_bytes" not in off

    monkeypatch.setattr(settings, "enable_local_gpu", True)
    monkeypatch.setattr(settings, "ollama_base_url", "http://127.0.0.1:1")
    unreachable = (await client.get("/api/gpu/vlm")).json()
    assert_answer(VlmStatus, unreachable)
    assert unreachable["error"] and not unreachable["reachable"]

    async def loaded() -> dict[str, Any]:
        return {
            "reachable": True,
            "model": "m",
            "loaded": True,
            "size_vram_bytes": 4,
            "expires_at": "2026-01-01T00:00:00Z",
        }

    for name in ("get_vlm_status", "load_vlm", "evict_vlm"):
        monkeypatch.setattr(f"app.api.routes_system.{name}", loaded)
    for answer in (
        await client.get("/api/gpu/vlm"),
        await client.post("/api/gpu/vlm/load"),
        await client.post("/api/gpu/vlm/evict"),
    ):
        assert answer.status_code == 200, answer.text
        assert_answer(VlmStatus, answer.json())


async def test_the_queue(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def set_paused(paused: bool) -> bool:  # the server keeps this in Redis
        return paused

    monkeypatch.setattr("app.api.routes_system.set_gpu_queue_paused", set_paused)
    for paused in (True, False):
        answer = await client.post("/api/gpu/queue", json={"paused": paused})
        assert answer.status_code == 200, answer.text
        assert_answer(QueueState, answer.json())

    started = datetime.now(UTC)
    job = SimpleNamespace(
        job_id="j1", function="extract_and_embed_job", args=("a",), enqueue_time=started
    )
    done = SimpleNamespace(
        job_id="j0",
        function="extract_and_embed_job",
        args=("b",),
        success=True,
        result={"status": "indexed"},
        start_time=started,
        finish_time=started + timedelta(seconds=2),
    )

    class Pool:
        async def aclose(self) -> None: ...

    async def connect() -> Pool:
        return Pool()

    async def snapshot(*_: object) -> tuple[list, list, list]:
        return [job], [("j2", job)], [done]

    monkeypatch.setattr(job_queue, "connect", connect)
    monkeypatch.setattr(job_queue, "snapshot", snapshot)

    async def not_paused() -> bool:
        return False

    monkeypatch.setattr(gpu_jobs, "is_gpu_queue_paused", not_paused)
    report = (await client.get("/api/gpu/jobs")).json()
    assert_answer(GpuJobsReport, report)
    assert "success" not in report["queued"][0] and report["recent"][0]["success"]
    assert "error" not in report

    async def unreachable() -> Pool:
        raise ConnectionError("down")

    monkeypatch.setattr(job_queue, "connect", unreachable)
    down = (await client.get("/api/gpu/jobs")).json()
    assert_answer(GpuJobsReport, down)
    assert down["error"] and "paused" not in down


async def test_the_spend_and_the_settings(client: httpx.AsyncClient) -> None:
    assert_answer(UsageBreakdown, (await client.get("/api/usage/breakdown")).json())
    async with AsyncSessionLocal() as db:
        await record_usage(db, provider="deepseek", model="m", input_tokens=10, output_tokens=10)
    used = (await client.get("/api/usage/breakdown")).json()
    assert_answer(UsageBreakdown, used)
    assert used["providers"]

    read = (await client.get("/api/settings/runtime")).json()
    assert_answer(RuntimeSettings, read)
    changed = await client.patch(
        "/api/settings/runtime", json={"values": {"daily_api_spend_cap_usd": None}}
    )
    assert changed.status_code == 200, changed.text
    assert_answer(RuntimeSettings, changed.json())
    # A switch stays a switch and a number stays a number.
    assert isinstance(read["enable_local_gpu"]["value"], bool)
    assert type(read["gpu_idle_unload_seconds"]["value"]) is int


async def test_the_keys(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secret_store, "SECRETS_DIR", tmp_path)
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    monkeypatch.setattr(api_keys, "_ENV_KEY_DEFAULTS", {"anthropic": None, "deepseek": None})

    async def no_refresh(refresh: bool = False) -> dict:
        return {}

    monkeypatch.setattr("app.api.routes_system.get_system_check", no_refresh)

    none = (await client.get("/api/settings/api-keys")).json()
    assert_answer(ApiKeysStatus, none)
    saved = await client.patch(
        "/api/settings/api-keys",
        headers={"X-Solid-Confirm": "save"},
        json={"anthropic": "sk-ant-saved-12345678"},
    )
    assert saved.status_code == 200, saved.text
    assert_answer(ApiKeysStatus, saved.json())
    assert "sk-ant-saved-12345678" not in saved.text

    unset = await client.post("/api/settings/api-keys/test", json={"provider": "deepseek"})
    assert unset.status_code == 200, unset.text
    assert_answer(ApiKeyTestResult, unset.json())


async def test_background_work_and_the_watchers(client: httpx.AsyncClient) -> None:
    first = (await client.get("/api/workload")).json()
    assert_answer(WorkloadStatus, first)
    changed = await client.patch("/api/workload", json={"schedule": "night"})
    assert_answer(WorkloadStatus, changed.json())
    running = await client.post("/api/workload/run-now")
    assert_answer(WorkloadStatus, running.json())
    assert running.json()["run_now_until"]

    assert_answer(WatcherStatus, (await client.get("/api/watcher/status")).json())
    for paused in (True, False):
        answer = await client.post("/api/watcher/pause-all", json={"paused": paused})
        assert answer.status_code == 200, answer.text
        assert_answer(WatcherStatus, answer.json())
