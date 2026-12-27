"""The module registry places every route and job, and never covers a safety part."""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute

from app.main import app
from app.module_registry import (
    ALWAYS_ON_JOBS,
    ALWAYS_ON_ROUTES,
    JOB_CALLS,
    MODULES,
)
from app.workers.arq_worker import WorkerSettings

BACKEND = Path(__file__).resolve().parents[1]
CONTRACTS = {
    c["id"]: c
    for c in tomllib.loads((BACKEND / "importlinter.toml").read_text(encoding="utf-8"))["contracts"]
}


def _routes(routes: list[Any]) -> Iterator[str]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield from (f"{method} {route.path}" for method in route.methods)
        elif isinstance(route, APIWebSocketRoute):
            yield f"WS {route.path}"
        elif hasattr(route, "original_router"):
            yield from _routes(route.original_router.routes)
        elif hasattr(route, "routes"):
            yield from _routes(route.routes)


def test_every_route_is_placed_exactly_once() -> None:
    placed = [r for module in MODULES for r in module.routes] + list(ALWAYS_ON_ROUTES)
    assert len(placed) == len(set(placed)), "a route is listed twice"
    assert sorted(placed) == sorted(_routes(app.routes))


def test_every_job_is_placed_exactly_once() -> None:
    placed = [j for module in MODULES for j in module.jobs] + list(ALWAYS_ON_JOBS)
    assert len(placed) == len(set(placed)), "a job is listed twice"
    assert sorted(placed) == sorted(f.__name__ for f in WorkerSettings.functions)
    assert {job.name.removeprefix("cron:") for job in WorkerSettings.cron_jobs} <= set(placed)


def test_approvals_quarantine_and_undo_are_never_switched_off() -> None:
    for route in (
        "GET /api/proposals",
        "POST /api/proposals/{proposal_id}/decide",
        "POST /api/proposals/decide-batch",
        "GET /api/quarantine/queue",
        "POST /api/quarantine/purge-preview",
        "POST /api/quarantine/purge",
        "GET /api/audit",
        "POST /api/audit/{audit_id}/rollback",
        "POST /api/vault/unlock",
        "POST /api/vault/unseal/{vault_item_id}",
        "POST /api/backup/snapshots/{audit_id}/restore-test",
        "GET /api/system/check",
    ):
        assert route in ALWAYS_ON_ROUTES


def test_the_modules_are_the_feature_groups_of_the_module_map() -> None:
    features = [k for k in CONTRACTS if k not in ("core", "adapters", "entry", "system-check")]
    assert sorted(m.key for m in MODULES) == sorted(features)
    keys = {m.key for m in MODULES}
    assert all(need in keys for m in MODULES for need in m.needs)
    assert all(call.module in keys for call in JOB_CALLS)


# Helpers the worker borrows from a module; they are not behaviour a switch would stop.
HELPERS = {"parse_uuid_safe", "seed_default_schedules"}


def test_every_call_from_the_worker_into_a_module_is_listed() -> None:
    feature_modules = {
        name: key
        for key, contract in CONTRACTS.items()
        if key not in ("core", "adapters", "entry", "system-check")
        for name in contract["source_modules"]
    }
    source = (BACKEND / "app" / "workers" / "arq_worker.py").read_text(encoding="utf-8")
    imported: set[tuple[str, str]] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        for name, key in feature_modules.items():
            if node.module == name or node.module.startswith(f"{name}."):
                imported |= {(key, a.name) for a in node.names if a.name not in HELPERS}
    listed = {(call.module, call.call) for call in JOB_CALLS}
    assert imported, "the worker's imports were not found"
    assert imported <= listed, f"not in JOB_CALLS: {imported - listed}"


@pytest.mark.asyncio
async def test_the_list_of_modules_is_served_with_all_on() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        body = (await client.get("/api/modules")).json()
    assert [m["key"] for m in body] == [m.key for m in MODULES]
    assert all(m["on"] for m in body)
    assert {"key": "chat", "name": "Project chat", "needs": ["search"], "on": True} in body
