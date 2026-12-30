""" "Show in folder" takes a file id, stays inside its watched folder and never runs the file."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path, PureWindowsPath
from typing import Any

import httpx
import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetStatus, Base, WatchedRoot
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.services import folder_picker

_DB_NAME = make_url(settings.database_url).database or ""
needs_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """No program is really started: what would be is written down."""
    calls: list[Any] = []
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_k: calls.append(command))
    return calls


def test_windows_selects_the_file_and_quotes_its_path(
    started: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    path = PureWindowsPath("D:\\Old papers, 2024\\run me & del.bat")
    folder_picker.show_in_folder(path)  # type: ignore[arg-type]
    (command,) = started
    assert command.endswith(f'explorer.exe" /select,"{path}"')
    with pytest.raises(folder_picker.CannotShow):
        folder_picker.show_in_folder(PureWindowsPath('D:\\a" b.txt'))  # type: ignore[arg-type]
    assert len(started) == 1


def test_other_systems_never_name_the_file_as_something_to_open(
    started: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "run me.sh"
    monkeypatch.setattr(sys, "platform", "linux")
    folder_picker.show_in_folder(target)
    monkeypatch.setattr(sys, "platform", "darwin")
    folder_picker.show_in_folder(target)
    assert started == [["xdg-open", str(tmp_path)], ["/usr/bin/open", "-R", str(target)]]


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers={"X-Solid-Request": "1"}
    ) as c:
        yield c
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _asset(root: Path, path: Path) -> uuid.UUID:
    async with AsyncSessionLocal() as db:
        folder = WatchedRoot(name=root.name, root_path=str(root))
        db.add(folder)
        await db.flush()
        asset = Asset(
            root_id=folder.id,
            full_path=str(path),
            filename=path.name,
            ext=path.suffix,
            size_bytes=1,
            status=AssetStatus.INDEXED,
        )
        db.add(asset)
        await db.commit()
        return asset.id


@needs_db
async def test_only_a_file_inside_its_watched_folder_is_shown(
    client: httpx.AsyncClient, started: list[Any], tmp_path: Path
) -> None:
    root = tmp_path / "watched"
    root.mkdir()
    inside = root / "start.bat"
    inside.write_text("echo hello", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")

    shown = await client.post(f"/api/assets/{await _asset(root, inside)}/show-in-folder")
    assert shown.status_code == 200, shown.text
    assert len(started) == 1
    assert "start.bat" not in str(started[0]) or "-R" in started[0] or "/select," in started[0]

    escaped = tmp_path / "second"
    escaped.mkdir()
    refused = await client.post(f"/api/assets/{await _asset(escaped, outside)}/show-in-folder")
    assert refused.status_code == 403
    gone = tmp_path / "third"
    gone.mkdir()
    missing = await client.post(f"/api/assets/{await _asset(gone, gone / 'no.txt')}/show-in-folder")
    assert missing.status_code == 404
    unknown = await client.post(f"/api/assets/{uuid.uuid4()}/show-in-folder")
    assert unknown.status_code == 404
    assert len(started) == 1
