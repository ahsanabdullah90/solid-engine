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

from app.db.session import get_db
from app.main import app
from app.module_registry import (
    ALWAYS_CALLS,
    ALWAYS_ON_JOBS,
    ALWAYS_ON_ROUTES,
    MODULES,
    SWITCHED_CALLS,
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
        "POST /api/move-sets",
        "GET /api/move-sets/latest",
        "POST /api/move-sets/{set_id}/undo",
        "POST /api/move-sets/{set_id}/decide",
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
    assert all(call.module in keys for call in (*SWITCHED_CALLS, *ALWAYS_CALLS))


APP = BACKEND / "app"
FEATURES = {
    name: key
    for key, contract in CONTRACTS.items()
    if key not in ("core", "adapters", "entry", "system-check")
    for name in contract["source_modules"]
}
SYSTEM_CHECK = CONTRACTS["system-check"]["source_modules"]


def _feature(module: str) -> str | None:
    for name, key in FEATURES.items():
        if module == name or module.startswith(f"{name}."):
            return key
    return None


def _endpoints(routes: list[Any]) -> Iterator[tuple[str, str]]:
    """("file under app/:function", "METHOD /path") for every route."""
    for route in routes:
        if isinstance(route, APIRoute):
            file = route.endpoint.__module__.removeprefix("app.").replace(".", "/") + ".py"
            for method in route.methods:
                yield f"{file}:{route.endpoint.__name__}", f"{method} {route.path}"
        elif hasattr(route, "original_router"):
            yield from _endpoints(route.original_router.routes)


def _imports_from_modules(source: str) -> Iterator[tuple[str, str, set[str]]]:
    """(module key, imported name, functions that use it) for imports anywhere in a file."""
    tree = ast.parse(source)
    found: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                key = _feature(f"{node.module}.{alias.name}") or _feature(node.module)
                if key:
                    found[alias.asname or alias.name] = (key, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if key := _feature(alias.name):
                    found[alias.asname or alias.name] = (key, alias.name)

    users: dict[str, set[str]] = {name: set() for name in found}

    def walk(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = function
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                inner = child.name
            if isinstance(child, ast.Name) and child.id in users:
                users[child.id].add(inner)
            walk(child, inner)

    walk(tree, "")
    for local, (key, name) in found.items():
        if users[local]:
            yield key, name, users[local]


def _core_and_entry_files() -> Iterator[Path]:
    for path in APP.rglob("*.py"):
        module = ".".join(path.relative_to(BACKEND).with_suffix("").parts)
        if _feature(module) or module in SYSTEM_CHECK or module == "app.module_registry":
            continue
        yield path


def test_every_call_into_a_module_is_listed_or_behind_its_own_route() -> None:
    routes = dict(_endpoints(app.routes))
    switched = {m.key: set(m.routes) for m in MODULES}
    listed = {(c.file, c.module, c.call) for c in (*SWITCHED_CALLS, *ALWAYS_CALLS) if c.file}
    seen: set[tuple[str, str, str]] = set()
    missing = []
    for path in _core_and_entry_files():
        file = path.relative_to(APP).as_posix()
        for key, name, users in _imports_from_modules(path.read_text(encoding="utf-8")):
            if name == "router":  # main.py including a module's routes
                continue
            seen.add((file, key, name))
            behind_switch = all(routes.get(f"{file}:{u}") in switched[key] for u in users)
            if not behind_switch and (file, key, name) not in listed:
                missing.append((file, key, name, sorted(users)))
    assert missing == []
    assert listed - seen == set(), "listed calls that are no longer in the code"


def test_a_call_is_not_both_switched_and_always_run() -> None:
    switched = {(c.file, c.call) for c in SWITCHED_CALLS if c.file}
    assert not switched & {(c.file, c.call) for c in ALWAYS_CALLS}


class _NoSwitches:
    async def get(self, *_: object, **__: object) -> None:
        return None


@pytest.mark.asyncio
async def test_the_list_of_modules_is_served_with_all_on() -> None:
    app.dependency_overrides[get_db] = _NoSwitches
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            answer = (await client.get("/api/modules")).json()
    finally:
        del app.dependency_overrides[get_db]
    body = answer["modules"]
    assert answer["readable"] is True
    assert [m["key"] for m in body] == [m.key for m in MODULES]
    assert all(m["on"] for m in body)
    assert {"key": "chat", "name": "Project chat", "needs": ["search"], "on": True} in body
