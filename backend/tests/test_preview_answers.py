"""How a file is sent to the browser from the preview and thumbnail addresses."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.api import routes_preview
from app.db.session import get_db
from app.main import app
from app.services.extractors import IMAGE_EXTENSIONS

SVG = '<svg xmlns="http://www.w3.org/2000/svg"></svg>'


@pytest.fixture
def send(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ask for a made-up file: no database, the record is made here."""
    records: dict[uuid.UUID, tuple[SimpleNamespace, Path]] = {}

    async def load(_: object, asset_id: uuid.UUID):
        return records[asset_id]

    monkeypatch.setattr(routes_preview, "_load_verified_asset_path", load)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: None)
    client = TestClient(app, base_url="http://localhost")

    def ask(name: str, content: bytes = b"x", address: str = "preview", **record: object):
        path = tmp_path / name
        path.write_bytes(content)
        asset_id = uuid.uuid4()
        fields = {"filename": name, "thumbnail_path": None, "extracted_text_preview": None}
        records[asset_id] = (SimpleNamespace(**{**fields, **record}), path)
        return client.get(f"/api/assets/{asset_id}/{address}")

    return ask


@pytest.mark.parametrize("address", ["preview", "thumbnail"])
def test_an_image_is_sent_with_a_set_type_and_may_run_nothing(send, address: str) -> None:
    answer = send("drawing.SVG", SVG.encode(), address)

    assert answer.status_code == 200 and answer.text == SVG
    assert answer.headers["content-type"] == "image/svg+xml"
    assert answer.headers["x-content-type-options"] == "nosniff"
    policy = answer.headers["content-security-policy"]
    assert policy.startswith("sandbox; default-src 'none'")
    assert "allow-" not in policy and "script" not in policy


def test_every_image_kind_has_a_set_type() -> None:
    assert IMAGE_EXTENSIONS | {".gif", ".svg"} == set(routes_preview.IMAGE_TYPES)


def test_a_pdf_keeps_the_browsers_viewer_and_takes_any_name(send) -> None:
    name = "رپورٹ 2027.pdf"
    answer = send(name, b"%PDF-1.4")

    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/pdf"
    assert answer.headers["content-disposition"] == f"inline; filename*=utf-8''{quote(name)}"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in answer.headers


def test_text_is_sent_as_text_and_not_guessed_at(send) -> None:
    answer = send("page.txt", b"<p>words</p>")

    assert answer.headers["content-type"].startswith("text/plain")
    assert answer.headers["x-content-type-options"] == "nosniff"
    stored = send("letter.docx", extracted_text_preview="Dear all")
    assert stored.text == "Dear all" and stored.headers["x-content-type-options"] == "nosniff"
