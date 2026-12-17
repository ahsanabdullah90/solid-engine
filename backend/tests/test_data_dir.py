"""DATA_DIR moves the database and Redis data out of the app folder; the default is unchanged."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import settings
from app.services import local_runtime


def test_default_keeps_data_inside_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "data_dir", "")
    assert local_runtime.data_root() == local_runtime.RUNTIME_DIR
    assert local_runtime.pgdata_dir() == local_runtime.RUNTIME_DIR / "pgdata"


def test_data_dir_moves_database_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    assert local_runtime.pgdata_dir() == tmp_path.resolve() / "pgdata"
    assert local_runtime.RUNTIME_DIR not in local_runtime.pgdata_dir().parents
