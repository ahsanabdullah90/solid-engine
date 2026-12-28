# ruff: noqa: F811  (the tests take the imported "client" fixture by name)
"""The workflow tables are made at startup, and a start never waits for ever for them."""

from __future__ import annotations

from typing import Any

import httpx
import psycopg
import pytest
from sqlalchemy import text
from test_api_routes import client, pytestmark  # noqa: F401

from app.db.session import engine
from app.modules.sorting import workflow
from app.workers import arq_worker

TABLES = "checkpoint_migrations, checkpoints, checkpoint_blobs, checkpoint_writes"


@pytest.fixture(autouse=True)
async def _missing_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind
    async with engine.begin() as conn:
        await conn.execute(text(f"DROP TABLE IF EXISTS {TABLES}"))
    monkeypatch.setattr(workflow, "_checkpoint_ready", set())


@pytest.fixture
def incidents(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    said: list[str] = []

    async def keep(**values: Any) -> dict[str, str]:
        said.append(values["error_code"])
        return {"id": "x"}

    monkeypatch.setattr(workflow, "record_incident", keep)
    return said


async def _indexes() -> list[bool]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class t ON t.oid = i.indrelid"
                " WHERE t.relname IN ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes')"
                " AND NOT i.indisprimary"
            )
        )
        return [row[0] for row in rows]


async def test_the_tables_are_made(client: httpx.AsyncClient, incidents: list[str]) -> None:
    await workflow.prepare_workflow_tables("api")

    assert await _indexes() == [True, True, True]
    assert incidents == []


async def test_an_open_transaction_elsewhere_does_not_hold_up_the_start(
    client: httpx.AsyncClient, incidents: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow, "CHECKPOINT_SETUP_TIMEOUT_SECONDS", 3)
    other = await psycopg.AsyncConnection.connect(workflow._psycopg_dsn())
    try:
        await other.set_isolation_level(psycopg.IsolationLevel.REPEATABLE_READ)
        await other.execute("SELECT 1")  # holds a snapshot, as a slow request would

        await workflow.prepare_workflow_tables("api")

        assert incidents == ["WORKFLOW_TABLES_NOT_READY"]
    finally:
        await other.close()

    async with workflow.compiled_graph_session():  # first use
        pass
    assert await _indexes() == [True, True, True]


async def test_the_worker_makes_them_when_it_starts(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arq_worker, "lower_process_priority", lambda: None)

    await arq_worker.on_worker_startup({})

    assert await _indexes() == [True, True, True]
