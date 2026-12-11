"""FastAPI route integration tests against a real PostgreSQL + pgvector database.

Opt-in: set RUN_DB_TESTS=1 and point DATABASE_URL at a *disposable* database whose
name contains "test" (all tables are dropped and recreated). CI runs these against
a pgvector service container. Redis and cloud LLMs are not needed.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Base
from app.db.session import create_tables_dev, engine
from app.main import app

_DB_NAME = make_url(settings.database_url).database or ""
_ENABLED = os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()

pytestmark = pytest.mark.skipif(
    not _ENABLED,
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Fresh schema per test; engine disposed so pooled connections never cross event loops."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def test_health_reports_database_and_pgvector(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/health")).json()
    assert body["database"] == "ok"
    assert body["pgvector"] == "ok"


async def test_roots_reconcile_dedup_quarantine_and_rollback(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    payload = b"zero-loss route test payload\n" * 500
    orig = tmp_path / "report.txt"
    dup = tmp_path / "report (1).txt"
    orig.write_bytes(payload)
    dup.write_bytes(payload)
    (tmp_path / "unique.txt").write_text("unique", encoding="utf-8")

    created = await client.post(
        "/api/roots", json={"name": "routes", "root_path": str(tmp_path), "local_only": True}
    )
    assert created.status_code == 201
    root_id = created.json()["id"]

    again = await client.post("/api/roots", json={"name": "dup", "root_path": str(tmp_path)})
    assert again.status_code == 409
    assert [r["id"] for r in (await client.get("/api/roots")).json()] == [root_id]

    patched = await client.patch(f"/api/roots/{root_id}", json={"use_polling": True})
    assert patched.status_code == 200
    assert patched.json()["use_polling"] is True

    rec = await client.post(f"/api/roots/{root_id}/reconcile")
    assert rec.status_code == 200
    assert rec.json()["stats"]["scanned"] == 3

    assets = (await client.get(f"/api/assets?root_id={root_id}")).json()
    assert {a["filename"] for a in assets} == {"report.txt", "report (1).txt", "unique.txt"}

    groups = (await client.get("/api/duplicates")).json()
    assert len(groups) == 1
    group = groups[0]
    assert group["match_type"] == "EXACT"
    assert group["reclaimable_bytes"] == len(payload)

    keep_id = next(m["asset_id"] for m in group["members"] if m["filename"] == "report.txt")
    resolved = await client.post(
        f"/api/duplicates/{group['id']}/resolve", json={"canonical_asset_id": keep_id}
    )
    assert resolved.status_code == 200
    assert orig.exists() and not dup.exists()
    assert any((tmp_path / ".solid_quarantine").rglob("*report (1).txt"))
    assert (await client.get("/api/duplicates")).json() == []

    logs = (await client.get("/api/audit?limit=10")).json()
    q_log = next(lg for lg in logs if lg["action_type"] == "QUARANTINE")
    rolled = await client.post(f"/api/audit/{q_log['id']}/rollback")
    assert rolled.status_code == 200
    assert dup.read_bytes() == payload

    summary = await client.get("/api/dashboard/summary")
    assert summary.status_code == 200


async def test_projects_categories_and_link_validation(client: httpx.AsyncClient) -> None:
    proj = await client.post("/api/projects", json={"name": "Alpha Launch"})
    assert proj.status_code == 201
    assert proj.json()["slug"] == "alpha-launch"
    assert (await client.post("/api/projects", json={"name": "Alpha Launch"})).status_code == 409
    assert len((await client.get("/api/projects")).json()) == 1

    cat = await client.post("/api/categories", json={"name": "Finance"})
    assert cat.status_code == 201
    assert (await client.post("/api/categories", json={"name": " finance "})).status_code == 409
    orphan = await client.post(
        "/api/categories", json={"name": "Tax", "parent_id": str(uuid.uuid4())}
    )
    assert orphan.status_code == 404

    link = await client.post(
        f"/api/assets/{uuid.uuid4()}/link",
        json={"target_type": "PROJECT", "target_id": proj.json()["id"]},
    )
    assert link.status_code == 404


async def test_unknown_ids_return_404(client: httpx.AsyncClient) -> None:
    missing = uuid.uuid4()
    assert (await client.patch(f"/api/roots/{missing}", json={"use_polling": True})).status_code == 404
    assert (await client.delete(f"/api/roots/{missing}")).status_code == 404
    assert (await client.post(f"/api/roots/{missing}/reconcile")).status_code == 404
    assert (await client.post(f"/api/duplicates/{missing}/ignore")).status_code == 404
    assert (await client.get("/api/incidents")).status_code == 200
