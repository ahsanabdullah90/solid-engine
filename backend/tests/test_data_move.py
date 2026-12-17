"""Database move: refuses unsafe targets, copies with a hash check, and keeps the old copy."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import REPO_ROOT
from app.services import data_move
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
