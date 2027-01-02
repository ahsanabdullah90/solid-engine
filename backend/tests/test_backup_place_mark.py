# ruff: noqa: F811  (the tests take the imported fixtures by name)
"""A folder place that is not really there (a drive that is not mounted) is never written into."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from test_cloud_outbound import database, needs_db  # noqa: F401

from app.api import routes as api_routes
from app.api import routes_system
from app.api.schemas import WatchedRootUpdate
from app.db.models import AuditLog, WatchedRoot
from app.db.models_system import (
    AppSetting,
    BackupJobKind,
    StorageVolume,
    VolumeKind,
)
from app.db.session import AsyncSessionLocal
from app.modules.backups import mark, routes, schedules
from app.modules.backups import runner as backup_runner
from app.services import folder_guard, storage_volumes
from app.services.backup_folder import Install

INSTALL = Install("pc-1a2b3c")
CHOSEN = "backup_target_dir"
KEPT = "backup_place_mark"


def test_the_mark_is_made_once_and_taken_over(tmp_path: Path) -> None:
    first = mark.ensure_mark(tmp_path)
    assert first == mark.read_mark(tmp_path) and len(first) == 32
    assert mark.ensure_mark(tmp_path) == first  # another computer's id is never overwritten
    (tmp_path / mark.MARK_FILE).write_text("", encoding="ascii")  # a write that was cut off
    assert mark.ensure_mark(tmp_path) == mark.read_mark(tmp_path) != ""


@needs_db
async def test_a_mark_of_zeros_is_replaced_and_the_next_run_works(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dumps_into_the_place(monkeypatch, lambda: None)
    (tmp_path / mark.MARK_FILE).write_bytes(bytes(32))  # as a power cut can leave it
    assert mark.read_mark(tmp_path) == ""

    await _choose(tmp_path)

    assert len(mark.read_mark(tmp_path)) == 32
    assert [p.name for p in tmp_path.iterdir()] == [mark.MARK_FILE]
    assert (await _run(tmp_path))["status"] == "ok"


def test_no_folder_is_made_for_a_mark(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        mark.ensure_mark(tmp_path / "gone")
    assert not (tmp_path / "gone").exists()


def _dumps_into_the_place(monkeypatch: pytest.MonkeyPatch, then: Callable[[], None]) -> list[str]:
    """A database copy that writes a file into the place, then `then` happens."""
    made: list[str] = []

    def dump(place: str, **kwargs: Any) -> dict[str, Any]:
        folder = Path(place) / "db_snapshots"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"solid_engine_{len(made)}.dump"
        path.write_bytes(b"made up")
        made.append(str(path))
        then()
        return {"status": "ok", "dump_path": str(path)}

    monkeypatch.setattr(backup_runner, "backup_postgres_db", dump)
    monkeypatch.setattr(backup_runner, "backup_profile", lambda target: {})
    return made


async def _run(target: Path, *, projects: bool = False) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        return await backup_runner._run_cycle(db, str(target), True, projects, 14)


async def _choose(target: Path) -> None:
    async with AsyncSessionLocal() as db:
        await backup_runner.set_backup_target(db, str(target))


async def _chosen_before_marks(target: Path) -> None:
    async with AsyncSessionLocal() as db:
        db.add(AppSetting(key=CHOSEN, value=str(target)))
        await db.commit()


async def _setting(key: str) -> Any:
    async with AsyncSessionLocal() as db:
        row = await db.get(AppSetting, key)
        return None if row is None else row.value


@needs_db
async def test_a_backup_runs_with_the_mark_and_not_without_it(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = _dumps_into_the_place(monkeypatch, lambda: None)
    await _choose(tmp_path)
    assert await _setting(KEPT) == {"path": str(tmp_path), "id": mark.read_mark(tmp_path)}
    assert (await _run(tmp_path))["status"] == "ok"

    for entry in sorted(tmp_path.rglob("*"), reverse=True):  # the drive is away: an empty folder
        entry.rmdir() if entry.is_dir() else entry.unlink()
    report = await _run(tmp_path)

    assert report["status"] == "failed" and report["reason"] == mark.PLACE_GONE
    assert len(made) == 1 and list(tmp_path.iterdir()) == []
    async with AsyncSessionLocal() as db:
        rows = list(await db.scalars(select(AuditLog).order_by(AuditLog.created_at)))
    assert rows[-1].action_type == "BACKUP_SNAPSHOT"
    assert rows[-1].details["status"] == "failed"
    assert rows[-1].details["reason"] == mark.PLACE_GONE


@needs_db
async def test_an_older_choice_is_taken_only_with_its_own_backup_on_another_disk(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = _dumps_into_the_place(monkeypatch, lambda: None)
    await _chosen_before_marks(tmp_path)
    monkeypatch.setattr(mark, "same_disk", lambda place, data: False)

    assert (await _run(tmp_path))["reason"] == mark.PLACE_GONE  # nothing of ours is in it
    assert made == [] and list(tmp_path.iterdir()) == []

    dump = tmp_path / "db_snapshots" / "solid_engine_old.dump"
    dump.parent.mkdir()
    dump.write_bytes(b"made up")
    async with AsyncSessionLocal() as db:
        db.add(
            AuditLog(
                action_type="BACKUP_SNAPSHOT",
                dest_path=str(tmp_path),
                details={"status": "ok", "database": {"dump_path": str(dump)}},
                reversible=False,
            )
        )
        for _ in range(60):  # as many nights with the drive away
            db.add(
                AuditLog(
                    action_type="BACKUP_SNAPSHOT",
                    dest_path=str(tmp_path),
                    details={"status": "failed"},
                    reversible=False,
                )
            )
        await db.commit()

    with monkeypatch.context() as here:  # on the data's own disk it may be the empty folder
        here.setattr(mark, "same_disk", lambda place, data: True)
        here.setattr(backup_runner.sys, "platform", "linux")
        assert (await _run(tmp_path))["reason"] == mark.PLACE_GONE
        assert not (tmp_path / mark.MARK_FILE).exists()

    assert (await _run(tmp_path))["status"] == "ok"
    assert await _setting(KEPT) == {"path": str(tmp_path), "id": mark.read_mark(tmp_path)}


@needs_db
async def test_a_drive_that_goes_between_two_steps_gets_nothing_more(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dumps_into_the_place(monkeypatch, (tmp_path / mark.MARK_FILE).unlink)
    copied: list[str] = []

    async def folders(db: Any) -> list[dict[str, Any]]:
        return [{"name": "Papers", "path": "/made/up", "slug": "papers", "section": "roots"}]

    monkeypatch.setattr(backup_runner, "collect_backup_folders", folders)
    monkeypatch.setattr(backup_runner, "mirror_project_folder", lambda *a, **k: copied.append("x"))
    monkeypatch.setattr(
        backup_runner, "choose_backup_method", lambda p, t: {"method": "rsync", "reason": "r"}
    )
    await _choose(tmp_path)

    report = await _run(tmp_path, projects=True)

    assert copied == []
    assert report["projects"]["Papers"] == {"status": "failed", "error": mark.PLACE_GONE}
    assert report["status"] == "partial" and report["reason"] == mark.PLACE_GONE


@needs_db
async def test_a_cloud_folder_that_is_not_there_still_gets_the_copy_on_this_computer(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place, here = tmp_path / "cloud", tmp_path / "data"
    place.mkdir()
    made = _dumps_into_the_place(monkeypatch, lambda: None)
    monkeypatch.setattr(backup_runner, "data_root", lambda: here)
    monkeypatch.setattr(backup_runner, "is_cloud_target", lambda target: True)
    monkeypatch.setattr(
        backup_runner, "choose_backup_method", lambda p, t: {"method": "restic", "reason": "r"}
    )
    monkeypatch.setattr(
        backup_runner, "restic_backup_folders", lambda *a, **k: pytest.fail("restic ran")
    )
    await _choose(place)
    (place / mark.MARK_FILE).unlink()

    report = await _run(place)

    assert made and Path(made[0]).is_relative_to(here)
    assert report["status"] == "partial" and report["reason"] == mark.PLACE_GONE
    assert list(place.iterdir()) == []


@needs_db
async def test_setup_and_snapshot_write_nothing_into_a_place_that_is_not_there(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _choose(tmp_path)
    (tmp_path / mark.MARK_FILE).unlink()
    monkeypatch.setattr(routes.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(routes, "setup_restic", lambda *a: pytest.fail("restic init ran"))
    monkeypatch.setattr(
        schedules, "restic_backup_folders", lambda *a, **k: pytest.fail("restic ran")
    )

    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as refused:
            await routes.restic_setup(x_solid_confirm="setup", db=db)
        repository = backup_runner.restic_repo_for_target(
            str(tmp_path), await backup_runner.get_install(db)
        )
        result = await schedules.run_restic_step(db, BackupJobKind.RESTIC_SNAPSHOT, repository)

    assert refused.value.detail == mark.PLACE_GONE
    assert result["status"] == "failed" and result["error"] == mark.PLACE_GONE
    assert list(tmp_path.iterdir()) == []


@needs_db
async def test_a_folder_named_for_one_run_must_have_been_chosen_before(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def idle() -> bool:
        return False

    monkeypatch.setattr(routes, "backup_running", idle)
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as refused:
            await routes.trigger_backup_now(
                routes.BackupRunRequest(backup_target=str(tmp_path)), db=db
            )
    assert refused.value.detail == mark.PLACE_GONE and list(tmp_path.iterdir()) == []


@needs_db
async def test_a_cloud_remote_and_switching_off_keep_no_mark(database: Any, tmp_path: Path) -> None:
    await _choose(tmp_path)
    async with AsyncSessionLocal() as db:
        await backup_runner.set_backup_target(db, "remote:backups")
        assert await backup_runner.place_problem(db, "remote:backups", INSTALL) is None
    assert await _setting(KEPT) is None


@needs_db
async def test_a_place_holding_a_watched_folder_is_never_written_into_and_says_so(
    database: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    incidents: list[str] = []

    async def record(**kwargs: Any) -> None:
        incidents.append(kwargs["message"])

    monkeypatch.setattr("app.services.incidents.record_incident", record)
    made = _dumps_into_the_place(monkeypatch, lambda: None)
    watched = tmp_path / "watched"
    watched.mkdir()
    await _choose(tmp_path)  # chosen earlier, when a place like this was still accepted
    async with AsyncSessionLocal() as db:
        root = WatchedRoot(name="Docs", root_path=str(watched), enabled=True, local_only=True)
        db.add(root)
        await db.commit()

    beside = tmp_path / "beside"  # stands for the folder the database is in
    monkeypatch.setattr(backup_runner, "data_root", lambda: beside)
    report = await _run(tmp_path)
    assert report["status"] == "failed" and "holds the watched folder 'Docs'" in report["reason"]
    # Nothing in the refused place itself; a database copy is still made beside the database.
    assert [Path(p).parent for p in made] == [beside / "db_snapshots"]

    async with AsyncSessionLocal() as db:  # also when named for one run, another being chosen
        await backup_runner.set_backup_target(db, "")
        assert "holds the watched folder" in str(
            await backup_runner.place_problem(db, str(tmp_path), INSTALL)
        )
        await backup_runner.set_backup_target(db, str(tmp_path))

    async with AsyncSessionLocal() as db:
        assert await folder_guard.pause_unsafe_roots(db) == [str(root.id)]
        with pytest.raises(HTTPException) as refused:
            await api_routes.update_watched_root(root.id, WatchedRootUpdate(enabled=True), db)
    assert refused.value.status_code == 422
    assert "backup place chosen on the Backups page" in str(refused.value.detail)
    assert "backup place chosen on the Backups page" in incidents[0]

    # "Resume" after "Pause everything" asks the same, and so does a drive that is back.
    async with AsyncSessionLocal() as db:
        db.add(AppSetting(key=routes_system.WATCHER_PAUSE_KEY, value=[str(root.id)]))
        volume = StorageVolume(
            mount_point=str(tmp_path), kind=VolumeKind.FIXED, paused_root_ids=[str(root.id)]
        )
        db.add(volume)
        await db.commit()
        await routes_system.pause_all_watchers(routes_system.WatcherPauseRequest(paused=False), db)
        assert (await db.get(WatchedRoot, root.id)).enabled is False

        async def found(*args: Any, **kwargs: Any) -> None:
            return None

        monkeypatch.setattr(storage_volumes, "refresh_storage_volumes", found)
        volume.is_online = True
        await db.commit()
        back = await storage_volumes.reconnect_volume(db, volume.id)
    assert back["resumed_roots"] == [] and "stays off" in back["message"]

    async with AsyncSessionLocal() as db:  # with another place it is switched on as before
        await backup_runner.set_backup_target(db, "")
        switched = await api_routes.update_watched_root(
            root.id, WatchedRootUpdate(enabled=True), db
        )
    assert switched.enabled is True
