"""Database move: refuses unsafe targets, copies with a hash check, and keeps the old copy."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import REPO_ROOT, settings
from app.services import data_move, database_copy, local_runtime
from app.services.data_move import DataMoveError


def test_refuses_a_folder_inside_the_app(tmp_path: Path) -> None:
    with pytest.raises(DataMoveError, match="inside the app folder"):
        data_move.check_new_data_folder(REPO_ROOT / "db-here", [])


def test_refuses_a_folder_inside_a_watched_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", lambda: [])
    watched = tmp_path / "Documents"
    with pytest.raises(DataMoveError, match="watched folder"):
        data_move.check_new_data_folder(watched / "db", [watched])


def test_refuses_a_cloud_synced_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    synced = tmp_path / "OneDrive"
    monkeypatch.setattr(
        data_move, "detect_cloud_sync_folders", lambda: [{"name": "OneDrive", "path": str(synced)}]
    )
    with pytest.raises(DataMoveError, match="OneDrive"):
        data_move.check_new_data_folder(synced / "db", [])


def test_refuses_a_non_empty_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", lambda: [])
    target = tmp_path / "db"
    target.mkdir()
    (target / "file.txt").write_text("x", encoding="utf-8")
    with pytest.raises(DataMoveError, match="must be empty"):
        data_move.check_new_data_folder(target, [])


def test_an_installed_app_refuses_the_move_and_touches_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(data_move.paths, "BUNDLED_DIR", tmp_path / "bundled")

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("nothing may be touched")

    monkeypatch.setattr(database_copy, "backup_postgres_db", never)
    monkeypatch.setattr(local_runtime, "stop_postgres", never)
    monkeypatch.setattr(local_runtime, "stop_redis", never)
    target = tmp_path / "new place"

    with pytest.raises(DataMoveError, match="installed app"):
        data_move.move_database_folder(target, watched_roots=[])

    assert not target.exists()


def test_copy_verified_checks_every_file(tmp_path: Path) -> None:
    src = tmp_path / "pgdata"
    (src / "base").mkdir(parents=True)
    (src / "PG_VERSION").write_text("16", encoding="utf-8")
    (src / "base" / "1").write_bytes(b"rows")
    assert data_move.copy_verified(src, tmp_path / "copy") == 2
    assert (tmp_path / "copy" / "base" / "1").read_bytes() == b"rows"


def test_set_env_value_replaces_only_that_line(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("A=1\nDATA_DIR=old\nB=2\n", encoding="utf-8")
    data_move.set_env_value(env, "DATA_DIR", "D:/db")
    assert env.read_text(encoding="utf-8").splitlines() == ["A=1", "B=2", "DATA_DIR=D:/db"]


def test_the_update_copies_leave_with_the_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    old, target = tmp_path / "old", tmp_path / "new"
    (old / "pgdata").mkdir(parents=True)
    (old / "pgdata" / "PG_VERSION").write_text("16", encoding="utf-8")
    (old / "before-update" / "db_snapshots").mkdir(parents=True)
    (old / "before-update" / "db_snapshots" / "a.dump").write_bytes(b"rows")
    (old / "db_snapshots").mkdir()
    (old / "db_snapshots" / "b.dump").write_bytes(b"older rows")
    (target / "db_snapshots").mkdir(parents=True)  # as the safety copy leaves it
    (target / "db_snapshots" / "c.dump").write_bytes(b"safety")
    monkeypatch.setattr(data_move, "check_new_data_folder", lambda *a: target)
    monkeypatch.setattr(data_move, "detect_cloud_sync_folders", lambda: [])
    monkeypatch.setattr(data_move, "REPO_ROOT", tmp_path / "app")
    monkeypatch.setattr(settings, "data_dir", str(old))
    monkeypatch.setattr(database_copy, "backup_postgres_db", lambda *_, **__: {"status": "ok"})
    for name in ("stop_redis", "stop_postgres", "start_postgres", "start_redis"):
        monkeypatch.setattr(local_runtime, name, lambda: None)
    monkeypatch.setattr(local_runtime, "port_open", lambda _: True)
    monkeypatch.setattr(data_move, "set_env_value", lambda *_: None)

    message = data_move.move_database_folder(target, [])

    assert (target / "before-update" / "db_snapshots" / "a.dump").read_bytes() == b"rows"
    assert not (old / "before-update").exists()
    assert list(old.glob("before-update.moved-*"))
    assert (target / "db_snapshots" / "b.dump").read_bytes() == b"older rows"
    assert (target / "db_snapshots" / "c.dump").exists() and list(old.glob("db_snapshots.moved-*"))
    for name in ("pgdata", "before-update", "db_snapshots"):
        assert f"{name}.moved-" in message
