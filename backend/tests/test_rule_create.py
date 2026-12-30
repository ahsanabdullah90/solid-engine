# ruff: noqa: F811  (the test takes the imported "client" fixture by name)
"""A rule made on the screen: only for some files, and only into an allowed folder."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database

from app.db import models
from app.db.session import AsyncSessionLocal, engine

pytestmark = [needs_database]


@pytest.fixture(autouse=True)
async def _fresh_connections() -> None:
    await engine.dispose(close=False)  # connections another test's event loop left behind


async def _category_and_folder(tmp_path: Path) -> str:
    mark = uuid.uuid4().hex[:8]
    async with AsyncSessionLocal() as db:
        category = models.Category(name=f"Bills {mark}")
        db.add_all([category, models.WatchedRoot(name=mark, root_path=str(tmp_path))])
        await db.commit()
        return str(category.id)


async def test_a_rule_with_an_allowed_folder_is_saved(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    body = {
        "name": "Bills",
        "ext": ".pdf",
        "target_type": "CATEGORY",
        "target_id": await _category_and_folder(tmp_path),
        "auto_move_folder": str(tmp_path / "bills"),
    }

    answer = await client.post("/api/rules", json=body)

    assert answer.status_code == 201, answer.text
    assert answer.json()["auto_move_folder"] == str((tmp_path / "bills").resolve())


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"ext": " ", "keyword_any": [""]}, "which files"),
        ({"auto_move_folder": "/somewhere/else"}, "move folder"),
        ({"target_id": str(uuid.uuid4())}, "not there"),
        ({"ext": "a/b"}, "one file type"),
        ({"ext": "pdf, docx"}, "one file type"),
        ({"ext": "tar.gz"}, "one file type"),
    ],
)
async def test_a_refused_rule_says_why(
    client: httpx.AsyncClient, tmp_path: Path, change: dict, says: str
) -> None:
    body = {
        "name": "Bills",
        "ext": ".pdf",
        "target_type": "CATEGORY",
        "target_id": await _category_and_folder(tmp_path),
        **change,
    }

    answer = await client.post("/api/rules", json=body)

    assert answer.status_code == 422, answer.text
    assert says in answer.json()["detail"]


@pytest.mark.parametrize("written", ["PDF", "pdf", ".pdf", "*.pdf", " .Pdf "])
async def test_a_file_type_is_stored_as_rules_compare_it(
    client: httpx.AsyncClient, tmp_path: Path, written: str
) -> None:
    body = {
        "name": "Bills",
        "ext": written,
        "target_type": "CATEGORY",
        "target_id": await _category_and_folder(tmp_path),
    }

    answer = await client.post("/api/rules", json=body)

    assert answer.status_code == 201, answer.text
    assert answer.json()["ext"] == ".pdf"
