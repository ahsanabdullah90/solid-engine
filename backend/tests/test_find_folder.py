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


def _yes(seen: dict) -> dict:
    return {key: value for key, value in seen.items() if key != "enough"}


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

    body = _yes(seen)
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
    body = _yes(
        (
            await _call(sessions, "POST", f"/api/roots/{root_id}/find/look", {"path": str(wrong)})
        ).json()
    )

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
    body = _yes(looked)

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
        body = _yes(looked)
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


async def test_a_file_only_online_is_not_opened(sessions, tmp_path, monkeypatch):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    opened: list[str] = []
    monkeypatch.setattr(find_folder, "is_online_only", lambda st: True)
    monkeypatch.setattr(find_folder, "compute_sha256", lambda path: opened.append(str(path)))

    url = f"/api/roots/{root_id}/find"
    seen = (await _call(sessions, "POST", f"{url}/look", {"path": str(here)})).json()
    refused = await _call(sessions, "POST", url, _yes(seen))

    assert (seen["online"], seen["matched"], seen["enough"]) == (3, 0, False)
    assert "only online" in refused.json()["detail"] and not opened


async def test_only_a_sample_is_compared_by_content(sessions, tmp_path, monkeypatch):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    monkeypatch.setattr(find_folder, "SAMPLE_FILES", 2)

    seen = (
        await _call(sessions, "POST", f"/api/roots/{root_id}/find/look", {"path": str(here)})
    ).json()

    assert (seen["matched"], seen["checked"], seen["checked_same"]) == (3, 2, 2)


async def test_a_moved_file_is_found_by_its_path_not_its_folder(sessions, tmp_path):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    async with sessions() as db:
        root = await db.get(WatchedRoot, root_id)
        other = WatchedRoot(
            name="Other", root_path=root.root_path + "-other", created_at=root.created_at
        )
        db.add(other)
        await db.flush()
        rows = (await db.scalars(select(Asset).where(Asset.root_id == root_id))).all()
        rows[0].root_id = other.id  # its record is of one folder, its file lies in this one
        away = f"C:\\Elsewhere\\{uuid.uuid4().hex}.txt"
        rows[1].full_path = away  # moved out: stays as it is
        rows[2].full_path = rows[2].full_path.upper()
        await db.commit()

    url = f"/api/roots/{root_id}/find"
    seen = (await _call(sessions, "POST", f"{url}/look", {"path": str(here)})).json()
    await _call(sessions, "POST", url, _yes(seen))

    async with sessions() as db:
        paths = [await db.scalar(select(Asset.full_path).where(Asset.id == r.id)) for r in rows]
    assert paths[0].startswith(str(here)) and paths[2].startswith(str(here))
    assert paths[1] == away


async def test_a_marker_of_another_computer_is_said_before_the_yes(sessions, tmp_path):
    root_id, here = await _loaded_folder(sessions, tmp_path, FILES)
    (here / ".solid_root").write_text("{}", encoding="utf-8")

    seen = (
        await _call(sessions, "POST", f"/api/roots/{root_id}/find/look", {"path": str(here)})
    ).json()

    assert seen["other_marker"] is True


async def test_a_folder_with_nothing_to_compare_is_refused(sessions, tmp_path):
    root_id, here = await _loaded_folder(sessions, tmp_path, {})
    url = f"/api/roots/{root_id}/find"

    seen = (await _call(sessions, "POST", f"{url}/look", {"path": str(here)})).json()
    refused = await _call(sessions, "POST", url, _yes(seen))

    assert seen["enough"] is False
    assert "new folder" in refused.json()["detail"]


async def test_files_that_leave_a_private_folder_stay_private(sessions, tmp_path):
    root_id, new = await _loaded_folder(sessions, tmp_path, {"a.txt": "words"})
    async with sessions() as db:
        root = await db.get(WatchedRoot, root_id)
        root.local_only = False
        top = f"/made-up/{uuid.uuid4().hex}"
        root.root_path = f"{top}/inner"
        (
            await db.scalars(select(Asset).where(Asset.root_id == root_id))
        ).one().full_path = f"{top}/inner/a.txt"
        outer = WatchedRoot(name="Outer", root_path=top, local_only=True)
        db.add(outer)
        await db.commit()
        seen = await find_folder.look(db, root_id, new)
        await find_folder.take_up(db, root_id, new, seen)
        await db.commit()
        asset = (await db.scalars(select(Asset).where(Asset.root_id == outer.id))).one()
        assert Path(asset.full_path).parent == new
