"""Switching Backups off never drops a safety step: the database copy and the backup-place rule.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy.engine import make_url

from app.api import routes
from app.config import settings
from app.db.models import Base
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.services import (
    data_move,
    database_copy,
    folder_guard,
    local_runtime,
    module_state,
    relocate,
    storage_places,
)

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture(autouse=True, params=["backups off", "list unreadable"])
async def _backups_off(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    value: Any = ["backups"] if request.param == "backups off" else "broken"
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value=value))
        await db.commit()
        # the setup is real
        if request.param == "backups off":
            assert await module_state.off_modules(db) == {"backups"}
        else:
            with pytest.raises(module_state.ModuleStateUnreadable):
                await module_state.off_modules(db)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


def _dump(made: list[str], status: str) -> Any:
    def dump(target_dir: str, **_: Any) -> dict[str, str]:
        made.append(str(target_dir))
        return {"status": status}

    return dump


@pytest.mark.parametrize("status", ["failed", "warning"])  # warning: written but not verified
async def test_relocation_stops_without_a_verified_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str
) -> None:
    made: list[str] = []
    monkeypatch.setattr(relocate, "check_marker", lambda folder, rid: "ok")
    monkeypatch.setattr(relocate, "backup_postgres_db", _dump(made, status))
    root = SimpleNamespace(id=uuid.uuid4(), root_path="D:\\Photos")
    async with AsyncSessionLocal() as db:
        with pytest.raises(relocate.RelocateError, match="dump"):
            await relocate.relocate_root(db, root, tmp_path)  # type: ignore[arg-type]
    assert len(made) == 1 and root.root_path == "D:\\Photos"


class _Stopped(Exception):
    """The move got as far as stopping the database."""


def _stop() -> None:
    raise _Stopped


@pytest.mark.parametrize(
    ("status", "outcome"),
    [("ok", _Stopped), ("failed", data_move.DataMoveError), ("warning", data_move.DataMoveError)],
)
async def test_a_data_move_copies_the_database_before_it_stops_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str, outcome: type[Exception]
) -> None:
    made: list[str] = []
    target = tmp_path / "new-place"
    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", lambda: [])
    monkeypatch.setattr(database_copy, "backup_postgres_db", _dump(made, status))
    monkeypatch.setattr(local_runtime, "stop_redis", _stop)
    monkeypatch.setattr(local_runtime, "stop_postgres", _stop)
    with pytest.raises(outcome):
        data_move.move_database_folder(target, [])
    assert made == [str(target.resolve())]


@pytest.mark.parametrize("where", ["at", "inside", "around"])
async def test_a_watched_folder_at_the_backup_place_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, where: str
) -> None:
    place = tmp_path / "drive" / "backups"
    (place / "inner").mkdir(parents=True)
    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models-elsewhere"))
    monkeypatch.setattr(folder_guard, "data_root", lambda: tmp_path / "db-elsewhere")
    folder = {"at": place, "inside": place / "inner", "around": place.parent}[where]
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=storage_places.BACKUP_TARGET_KEY, value=str(place)))
        await db.commit()
        with pytest.raises(HTTPException, match="backup place"):
            await routes._refuse_unsafe_folder(db, folder)
