"""Restore check: never touches the live database; only a throwaway 'restore_check_' copy."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import local_runtime


def test_refuses_the_live_database_name(tmp_path: Path) -> None:
    live = str(local_runtime.db_params()["database"])
    with pytest.raises(local_runtime.LocalRuntimeError):
        local_runtime.restore_dump_to_check_database(tmp_path / "x.dump", live)


def test_refuses_any_name_without_the_check_prefix(tmp_path: Path) -> None:
    with pytest.raises(local_runtime.LocalRuntimeError):
        local_runtime.restore_dump_to_check_database(tmp_path / "x.dump", "solid_engine_copy")


def test_creates_restores_and_drops_only_the_check_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, ...]] = []

    class Done:
        returncode = 0
        stdout = stderr = b""

    def fake_client(name: str, *args: str) -> Done:
        calls.append((name, *args))
        return Done()

    def fake_count(database: str) -> int:
        calls.append(("count", database))
        return 12

    monkeypatch.setattr(local_runtime, "_pg_client", fake_client)
    monkeypatch.setattr(local_runtime, "_table_count", fake_count)
    result = local_runtime.restore_dump_to_check_database(tmp_path / "x.dump", "restore_check_abc")

    assert [c[0] for c in calls] == ["createdb", "pg_restore", "count", "dropdb"]
    assert all("restore_check_abc" in c for c in calls)
    assert "Live database untouched" in result
