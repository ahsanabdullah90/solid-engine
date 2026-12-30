"""The routes name a backup and a copy only from what is in the picked folder."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from test_module_catch_up import _fresh_database
from test_other_computer import _dump
from test_rename_recovery import pytestmark as pytestmark

from app import load_state, paths
from app.db.models import Project, WatchedRoot
from app.db.session import AsyncSessionLocal, engine
from app.main import app
from app.modules.backups import other_computer, routes_new_computer
from app.services import folder_picker, secret_store

KEY = "typed-recovery-key"


@pytest.fixture(autouse=True)
async def _database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    await engine.dispose(close=False)
    await _fresh_database()
    monkeypatch.setattr(routes_new_computer, "_picked", {})
    monkeypatch.setattr(routes_new_computer, "data_root", lambda: tmp_path / "data")
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    monkeypatch.setattr(paths, "RESTART_FILE", tmp_path / "restart.request")
    monkeypatch.setattr(secret_store, "SECRETS_DIR", tmp_path / "secrets")
    monkeypatch.setenv("SOLID_STOP_FILE", str(tmp_path / "stop"))
    monkeypatch.setattr(folder_picker, "pick_folder", lambda: str(tmp_path / "place"))
    _dump(tmp_path / "place" / "old-pc-0a1b2c" / "db_snapshots", "solid_engine_1.dump", b"one")
    yield
    await engine.dispose()


def _web() -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Solid-Request": "1"},
    )


async def test_the_listed_copy_is_asked_for_and_the_app_restarts(tmp_path: Path) -> None:
    async with _web() as web:
        early = await web.post("/api/new-computer/load", json={"backup": "x", "copy_name": "y"})
        listed = (await web.post("/api/new-computer/place")).json()
        for folder, name in [
            ("old-pc-0a1b2c", "../../../etc/passwd"),
            ("..", "solid_engine_1.dump"),
            (str(tmp_path), "solid_engine_1.dump"),
        ]:
            refused = await web.post(
                "/api/new-computer/load", json={"backup": folder, "copy_name": name}
            )
            assert refused.status_code == 404
        assert not (tmp_path / "restart.request").exists()
        loaded = await web.post(
            "/api/new-computer/load",
            json={"backup": "old-pc-0a1b2c", "copy_name": "solid_engine_1.dump"},
        )
        status = (await web.get("/api/new-computer")).json()

    assert early.status_code == 409 and loaded.status_code == 202
    assert [b["folder"] for b in listed["backups"]] == ["old-pc-0a1b2c"]
    assert (tmp_path / "restart.request").exists() and status["loading"] and status["empty"]


async def test_a_computer_with_a_folder_is_refused_and_what_was_made_is_counted(
    tmp_path: Path,
) -> None:
    async with AsyncSessionLocal() as db:
        db.add_all(
            [
                WatchedRoot(name="w", root_path=str(tmp_path)),
                Project(name="P", slug="p"),
            ]
        )
        await db.commit()
    async with _web() as web:
        status = (await web.get("/api/new-computer")).json()
        refused = await web.post("/api/new-computer/place")

    assert (status["empty"], status["projects"], status["categories"]) == (False, 1, 0)
    assert refused.status_code == 409


async def test_without_the_supervisor_nothing_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SOLID_STOP_FILE")
    async with _web() as web:
        await web.post("/api/new-computer/place")
        refused = await web.post(
            "/api/new-computer/load",
            json={"backup": "old-pc-0a1b2c", "copy_name": "solid_engine_1.dump"},
        )

    assert refused.status_code == 409 and "SolidEngine.bat" in refused.json()["detail"]
    assert not load_state.waiting()


async def test_the_key_goes_to_the_backup_once_and_into_no_log_or_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repo = tmp_path / "place" / "old-pc-0a1b2c" / "solid-engine-restic"
    repo.mkdir()
    (repo / "config").write_text("x", "utf-8")
    typed: list[str] = []

    def refuse(repository: str, key: str) -> list:
        typed.append(key)
        raise other_computer.OtherBackupError("This recovery key does not open the backup.")

    monkeypatch.setattr(other_computer, "open_backup", refuse)
    caplog.set_level(logging.DEBUG)
    async with _web() as web:
        await web.post("/api/new-computer/place")
        refused = await web.post(
            "/api/new-computer/open", json={"backup": "old-pc-0a1b2c", "key": KEY}
        )
        too_long = await web.post(
            "/api/new-computer/open", json={"backup": "old-pc-0a1b2c", "key": KEY * 20}
        )

        no_folder = await web.post("/api/new-computer/open", json={"key": KEY})

    assert typed == [KEY] and refused.status_code == 409
    assert KEY not in no_folder.text
    assert KEY not in refused.text and KEY not in too_long.text and KEY not in caplog.text


async def test_only_the_fetched_copy_is_removed(tmp_path: Path) -> None:
    fetched = _dump(tmp_path / "data" / "from-other-computer", "solid_engine_2.dump", b"two")
    original = tmp_path / "place" / "old-pc-0a1b2c" / "db_snapshots" / "solid_engine_1.dump"
    async with _web() as web:
        before = (await web.get("/api/new-computer")).json()["fetched_copy"]
        removed = await web.post("/api/new-computer/remove-copy")

    assert before and removed.status_code == 204
    assert not fetched.exists() and list(fetched.parent.iterdir()) == [] and original.exists()
