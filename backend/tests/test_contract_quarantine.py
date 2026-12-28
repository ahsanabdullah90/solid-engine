"""The Quarantine screen's answers match their response models."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from contract import assert_answer

from app.api.schemas import PurgePreview, PurgeResult, QuarantineQueue
from app.config import settings
from app.db.models import Asset, Base
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.modules.cloud_storage.routes_analytics import StorageAnalytics
from app.services.executor import SafeExecutor

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1", reason="needs a disposable PostgreSQL (RUN_DB_TESTS=1)"
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Fresh schema per test; engine disposed so pooled connections never cross event loops."""
    await engine.dispose(close=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as http:
        yield http
    await engine.dispose()


async def _watched(client: httpx.AsyncClient, folder: Path, *names: str) -> dict[str, str]:
    """Watch a folder holding these files, last changed long ago; returns their ids."""
    long_ago = time.time() - 400 * 86400
    for name in names:
        file = folder / name
        file.write_text(f"words of {name}", encoding="utf-8")
        os.utime(file, (long_ago, long_ago))
    root = await client.post("/api/roots", json={"name": "bin", "root_path": str(folder)})
    await client.post(f"/api/roots/{root.json()['id']}/reconcile")
    assets = (await client.get(f"/api/assets?root_id={root.json()['id']}")).json()
    return {a["filename"]: a["id"] for a in assets}


async def _set_aside(asset_id: str) -> None:
    async with AsyncSessionLocal() as db:
        await SafeExecutor.quarantine_asset(
            db, await db.get(Asset, uuid.UUID(asset_id)), reason="t"
        )


async def test_a_new_install(client: httpx.AsyncClient) -> None:
    queue = (await client.get("/api/quarantine/queue")).json()
    assert_answer(QuarantineQueue, queue)
    assert queue["items"] == []
    assert_answer(StorageAnalytics, (await client.get("/api/analytics/storage")).json())


async def test_the_storage_breakdown(client: httpx.AsyncClient, tmp_path: Path) -> None:
    ids = await _watched(client, tmp_path, "plan.txt", "receipt")
    project = await client.post("/api/projects", json={"name": "Alpha"})
    category = await client.post("/api/categories", json={"name": "Money"})
    for asset_id, kind, target in (
        (ids["plan.txt"], "PROJECT", project),
        (ids["receipt"], "CATEGORY", category),
    ):
        linked = await client.post(
            f"/api/assets/{asset_id}/link",
            json={"target_type": kind, "target_id": target.json()["id"]},
        )
        assert linked.status_code == 200

    answer = (await client.get("/api/analytics/storage")).json()
    assert_answer(StorageAnalytics, answer)
    assert answer["by_project"] and answer["by_category"] and answer["cold_files"]
    assert {b["ext"] for b in answer["by_extension"]} == {".txt", "(none)"}


async def test_the_queue_the_preview_and_the_purge(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _watched(client, tmp_path, "one.txt", "two.txt", "three.txt")
    for asset_id in ids.values():
        await _set_aside(asset_id)
    queue = (await client.get("/api/quarantine/queue?retention_days=1")).json()
    assert_answer(QuarantineQueue, queue)
    assert queue["total_items"] == 3

    async def preview(*asset_ids: str) -> dict:
        response = await client.post(
            "/api/quarantine/purge-preview", json={"asset_ids": list(asset_ids)}
        )
        answer = response.json()
        assert_answer(PurgePreview, answer)
        return answer

    unknown = str(uuid.uuid4())
    young = await preview(ids["one.txt"], unknown)
    assert young["items"][0]["blocked"] == "too_young"
    assert young["items"][1] == {"asset_id": unknown, "blocked": "not_quarantined"}

    monkeypatch.setattr(settings, "quarantine_min_age_days", 0)
    old = await preview(*ids.values())
    assert old["only_copy_count"] == 3 and old["items"][0]["blocked"] is None

    gone = next(i for i in queue["items"] if i["filename"] == "three.txt")
    Path(gone["quarantine_path"]).unlink()
    purged = await client.post(
        "/api/quarantine/purge",
        json={
            "asset_ids": [ids["one.txt"], ids["two.txt"], ids["three.txt"]],
            "confirm_phrase": "PERMANENTLY_PURGE",
            "acknowledged_ids": [ids["one.txt"]],
        },
    )
    answer = purged.json()
    assert_answer(PurgeResult, answer)
    assert answer["purged"] == [ids["one.txt"]]
    assert answer["missing"] == [ids["three.txt"]]
    assert [s["asset_id"] for s in answer["skipped"]] == [ids["two.txt"]]
