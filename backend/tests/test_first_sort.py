# ruff: noqa: F811  (the test takes the imported "client" fixture by name)
"""Sorting a file on request on a new install, when the workflow tables do not exist yet."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from test_api_routes import client, pytestmark  # noqa: F401

from app.db import models
from app.db.session import AsyncSessionLocal, engine
from app.modules.sorting import workflow


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


async def test_the_first_sort_does_not_wait_for_its_own_request(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "DROP TABLE IF EXISTS checkpoint_migrations, checkpoints, checkpoint_blobs,"
                " checkpoint_writes"
            )
        )
    monkeypatch.setattr(workflow, "_checkpoint_ready", set())
    note = tmp_path / "note.txt"
    note.write_text("the same words", encoding="utf-8")
    async with AsyncSessionLocal() as db:
        root = models.WatchedRoot(name="tmp", root_path=str(tmp_path), local_only=True)
        db.add(root)
        await db.flush()
        asset = models.Asset(
            root_id=root.id,
            full_path=str(note),
            filename=note.name,
            ext=".txt",
            size_bytes=note.stat().st_size,
            sha256="0" * 64,
        )
        db.add(asset)
        await db.commit()

    # Without the fix the table setup waits for the request's own transaction, for ever.
    answer = await asyncio.wait_for(client.post(f"/api/assets/{asset.id}/classify"), timeout=30)

    assert answer.status_code == 200, answer.text
