"""The run in parts: every file once, nothing shared between parts, a lost case fails it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def parts(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(BACKEND))  # CI runs plain `pytest`: `scripts` is not found
    from scripts import test_parts

    return test_parts


def test_every_file_is_in_exactly_one_part(parts) -> None:
    files = sorted((BACKEND / "tests").rglob("test_*.py"))
    lists = parts.split(files, 4)

    assert len(lists) == 4
    assert sorted(file for one in lists for file in one) == files


def test_parts_share_no_database_redis_number_or_folder(parts, tmp_path: Path) -> None:
    base = {"RUN_DB_TESTS": "1", "DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/x_test"}
    envs = [parts.part_env(base, number, tmp_path / str(number)) for number in (1, 2)]

    for key in ("DATABASE_URL", "REDIS_URL", "TMPDIR", "TEMP", "TMP", "COVERAGE_FILE"):
        assert envs[0][key] != envs[1][key], key
    assert envs[0]["DATABASE_URL"].endswith("/x_test_1")
    assert envs[1]["REDIS_URL"] == "redis://localhost:6379/2"


def test_without_a_database_the_addresses_are_left_alone(parts, tmp_path: Path) -> None:
    env = parts.part_env({}, 1, tmp_path / "1")

    assert "DATABASE_URL" not in env and "REDIS_URL" not in env


def _small_suite(folder: Path, body: str) -> None:
    (folder / "tests").mkdir()
    (folder / "tests" / "test_one.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    (folder / "tests" / "test_two.py").write_text(body, encoding="utf-8")


def test_a_failing_part_fails_the_run(
    parts,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capfdbinary: pytest.CaptureFixture[bytes],
) -> None:
    _small_suite(tmp_path, "def test_b():\n    assert False\n")
    monkeypatch.setattr(parts, "BACKEND_DIR", tmp_path)
    monkeypatch.delenv("RUN_DB_TESTS", raising=False)

    assert parts.run(2) == 1
    assert b"2 of 2 cases ran" in capfdbinary.readouterr().out


def test_fewer_cases_than_the_whole_set_fails_the_run(
    parts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _small_suite(tmp_path, "def test_b():\n    pass\n")
    monkeypatch.setattr(parts, "BACKEND_DIR", tmp_path)
    monkeypatch.delenv("RUN_DB_TESTS", raising=False)
    assert parts.run(2) == 0

    monkeypatch.setattr(parts, "_collected", lambda env: 3)
    assert parts.run(2) == 1


def test_a_database_not_named_for_tests_is_refused_before_connecting(
    parts, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncpg

    async def never(*_a: object, **_k: object) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(asyncpg, "connect", never)
    live = "postgresql+asyncpg://u:p@localhost:5432/solid_engine"

    with pytest.raises(SystemExit, match="contains 'test'"):
        asyncio.run(parts._make_databases([f"{live}_1"], live))


def test_only_a_database_named_for_tests_is_emptied(monkeypatch: pytest.MonkeyPatch) -> None:
    import fresh_database

    async def never() -> None:
        raise AssertionError("connected")

    live = SimpleNamespace(url=SimpleNamespace(database="solid_engine"))
    monkeypatch.setattr(fresh_database, "engine", live)
    monkeypatch.setattr(fresh_database, "create_tables_dev", never)

    with pytest.raises(RuntimeError, match="not named for tests"):
        asyncio.run(fresh_database.empty_tables())
