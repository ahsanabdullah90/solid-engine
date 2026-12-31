"""A watched folder of another computer, found again: nothing changes before the yes."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.db.models import Asset, AssetStatus, AuditLog, Base, WatchedRoot
from app.db.models_system import AppSetting
from app.db.session import get_db
from app.main import app
from app.services import find_folder
from app.services.hashing import compute_sha256
from app.services.root_marker import check_marker

pytestmark = pytest.mark.skipif(
    not os.getenv("RUN_DB_TESTS"), reason="needs a throwaway database (RUN_DB_TESTS=1)"
)


@pytest.fixture
async def sessions():
    engine = create_async_engine(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    yield maker
    await engine.dispose()


@pytest.fixture(autouse=True)
def dump(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(find_folder, "backup_postgres_db", lambda *a, **k: {"status": "ok"})


async def _loaded_folder(sessions, tmp_path: Path, files: dict[str, str]):
    """A folder as another computer left it (Windows paths), and this computer's copy of it."""
    old = f"C:\\Made up\\{uuid.uuid4().hex}"
    here = tmp_path / "copied"
    here.mkdir()
    async with sessions() as db:
        root = WatchedRoot(
            name="Docs",
            root_path=old,
            enabled=False,
            local_only=True,
            created_at=datetime.now(UTC) - timedelta(days=2),
        )
        db.add(root)
        await db.flush()
        for name, text in files.items():
            file = here / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
            db.add(
                Asset(
                    root_id=root.id,
                    filename=file.name,
                    ext=".txt",
                    size_bytes=len(text),
                    full_path=old + "\\" + name.replace("/", "\\"),
                    sha256=str(compute_sha256(file)),
                    status=AssetStatus.INDEXED,
                )
            )
        db.add(AuditLog(action_type="LOADED_ON_NEW_COMPUTER", reversible=False))
        await db.commit()
    return root.id, here


async def _call(sessions, method: str, url: str, body: dict | None = None):
    async def get_session():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = get_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"X-Solid-Request": "1"},
        ) as client:
            return await client.request(method, url, json=body)
    finally:
        app.dependency_overrides.pop(get_db, None)


FILES = {"a.txt": "one", "sub/b.txt": "two", "c.txt": "three"}


async def test_looking_changes_nothing_and_the_yes_takes_the_folder_up(sessions, tmp_path):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    (here / "c.txt").write_text("changed", encoding="utf-8")
    (here / "extra.txt").write_text("new", encoding="utf-8")
    listed = await _call(sessions, "GET", "/api/roots/to-find")
    assert str(root_id) in [f["root_id"] for f in listed.json()]

    looked = await _call(sessions, "POST", f"/api/roots/{root_id}/find/look", {"path": str(here)})

    seen = looked.json()
    assert (seen["matched"], seen["changed"], seen["missing"], seen["new"]) == (2, 1, 0, 1)
    assert seen["enough"] is True
    assert not (here / ".solid_root").exists()
    async with sessions() as db:
        assert (await db.get(WatchedRoot, root_id)).enabled is False

    body = {k: seen[k] for k in ("path", "matched", "changed", "missing", "new")}
    done = await _call(sessions, "POST", f"/api/roots/{root_id}/find", body)

    assert done.status_code == 200, done.text
    assert done.json()["files_updated"] == 3
    assert check_marker(here, str(root_id)) == "ok"
    async with sessions() as db:
        root = await db.get(WatchedRoot, root_id)
        assert root.root_path == str(here) and root.enabled and root.local_only
        paths = set(await db.scalars(select(Asset.full_path).where(Asset.root_id == root_id)))
    assert paths == {str(here / "a.txt"), str(here / "sub" / "b.txt"), str(here / "c.txt")}
    again = await _call(sessions, "GET", "/api/roots/to-find")
    assert str(root_id) not in [f["root_id"] for f in again.json()]


async def test_a_wrong_folder_is_refused_and_stays_untouched(sessions, tmp_path):
    root_id, _ = await _loaded_folder(sessions, tmp_path, FILES)
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    (wrong / "a.txt").write_text("one", encoding="utf-8")
    body = {"path": str(wrong), "matched": 1, "changed": 0, "missing": 2, "new": 0}

    refused = await _call(sessions, "POST", f"/api/roots/{root_id}/find", body)

    assert refused.status_code == 422
    assert "Fewer than half" in refused.json()["detail"]
    assert not (wrong / ".solid_root").exists()


async def test_a_folder_that_changed_after_the_look_is_refused(sessions, tmp_path):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    looked = (
        await _call(sessions, "POST", f"/api/roots/{root_id}/find/look", {"path": str(here)})
    ).json()
    (here / "a.txt").write_text("other", encoding="utf-8")
    body = {k: looked[k] for k in ("path", "matched", "changed", "missing", "new")}

    refused = await _call(sessions, "POST", f"/api/roots/{root_id}/find", body)

    assert refused.status_code == 422
    assert not (here / ".solid_root").exists()


async def test_while_everything_is_paused_the_folder_waits(sessions, tmp_path):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    async with sessions() as db:
        row = await db.get(AppSetting, "watcher_global_pause")
        if row is None:
            db.add(AppSetting(key="watcher_global_pause", value=[]))
        else:
            row.value = []
        await db.commit()
    try:
        looked = (
            await _call(sessions, "POST", f"/api/roots/{root_id}/find/look", {"path": str(here)})
        ).json()
        body = {k: looked[k] for k in ("path", "matched", "changed", "missing", "new")}
        await _call(sessions, "POST", f"/api/roots/{root_id}/find", body)
        async with sessions() as db:
            assert (await db.get(WatchedRoot, root_id)).enabled is False
            assert str(root_id) in (await db.get(AppSetting, "watcher_global_pause")).value
    finally:
        async with sessions() as db:
            await db.delete(await db.get(AppSetting, "watcher_global_pause"))
            await db.commit()


async def test_a_folder_that_was_never_loaded_cannot_be_taken_up(sessions, tmp_path):
    refused = await _call(
        sessions, "POST", f"/api/roots/{uuid.uuid4()}/find/look", {"path": str(tmp_path)}
    )
    assert refused.status_code == 422
