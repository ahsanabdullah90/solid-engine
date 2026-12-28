"""The copy of the database that is made before an update changes it.

The tests that run scripts/migrate.py need a disposable database server: RUN_DB_TESTS=1 and a
DATABASE_URL whose database name contains "test". They make their own databases on it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.services import database_copy

BACKEND = Path(__file__).resolve().parents[1]
_URL = make_url(settings.database_url)
needs_database = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in str(_URL.database).lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


# ------------------------------------------------------------------ the copy
@pytest.fixture
def copies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The real copy code, with a stand-in for pg_dump and pg_restore."""
    monkeypatch.setattr(database_copy, "data_root", lambda: tmp_path)
    dump(monkeypatch, "print('rows')")
    monkeypatch.setattr(
        database_copy, "pg_restore_list", lambda _path, _timeout: (True, "readable")
    )
    return tmp_path / "before-update"


def dump(monkeypatch: pytest.MonkeyPatch, program: str) -> None:
    command = ([sys.executable, "-c", program], None)
    monkeypatch.setattr(database_copy, "pg_dump_command", lambda *_args: command)


def test_one_copy_per_version_and_only_the_newest_three(copies: Path) -> None:
    for age, version in enumerate(["0009", "0010", "0011", "0012"]):
        made = database_copy.copy_before_update(version, 1000)
        os.utime(made, (1000 + age, 1000 + age))
    again = database_copy.copy_before_update("0012", 1000)  # a second try of the same update

    kept = database_copy.update_copies()
    assert kept[0] == again
    assert [copy.parents[1].name for copy in kept] == ["0012", "0011", "0010"]


@pytest.mark.parametrize("trouble", ["pg_dump fails", "does not verify", "no room"])
def test_a_copy_that_cannot_be_trusted_is_refused(
    copies: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    good = database_copy.copy_before_update("0011", 1000)
    if trouble == "pg_dump fails":
        dump(monkeypatch, "raise SystemExit(1)")
    if trouble == "does not verify":
        monkeypatch.setattr(
            database_copy, "pg_restore_list", lambda _path, _timeout: (False, "torn")
        )
    size = 10**18 if trouble == "no room" else 1000

    with pytest.raises(database_copy.CopyFailed):
        database_copy.copy_before_update("0012", size)

    assert database_copy.update_copies() == [good]


def test_a_copy_that_takes_too_long_says_so_in_plain_words(
    copies: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump(monkeypatch, "import time; time.sleep(30)")
    monkeypatch.setattr(database_copy, "UPDATE_COPY_TIMEOUT", 1)

    with pytest.raises(database_copy.CopyFailed) as refused:
        database_copy.copy_before_update("0012", 1000)

    message = str(refused.value)
    assert "took longer than" in message and "was stopped" in message
    assert "Command" not in message  # not the raw subprocess text
    assert list(copies.rglob("*.dump")) == []


# ------------------------------------------------------------------ scripts/migrate.py
class Database:
    def __init__(self, name: str, data: Path) -> None:
        self.url = _URL.set(database=name).render_as_string(hide_password=False)
        self.plain = self.url.replace("+asyncpg", "")
        self.data = data
        self.env = {**os.environ, "DATABASE_URL": self.url, "DATA_DIR": str(data)}

    def run(self, *command: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, *command],
            cwd=BACKEND,
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )

    def revision(self) -> str:
        with psycopg.connect(self.plain) as conn:
            return conn.execute("select version_num from alembic_version").fetchone()[0]

    def copies(self) -> list[Path]:
        return list(self.data.glob("before-update/*/db_snapshots/*.dump"))


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    name = f"upgrade_test_{uuid.uuid4().hex[:12]}"
    server = _URL.render_as_string(hide_password=False).replace("+asyncpg", "")
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'create database "{name}"')
    try:
        yield Database(name, tmp_path)
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(f'drop database "{name}" with (force)')


def heads() -> tuple[str, str]:
    """The newest revision and the one before it."""
    from alembic.script import ScriptDirectory

    script = ScriptDirectory(str(BACKEND / "alembic"))
    newest = script.get_current_head()
    return newest, script.get_revision(newest).down_revision


@needs_database
def test_a_pending_migration_makes_exactly_one_copy(database: Database) -> None:
    newest, previous = heads()
    fresh = database.run("scripts/migrate.py")
    assert fresh.returncode == 0, fresh.stdout + fresh.stderr
    assert database.revision() == newest and database.copies() == []

    assert database.run("-m", "alembic", "downgrade", previous).returncode == 0
    updated = database.run("scripts/migrate.py")
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert "Copy of the database from before this update" in updated.stdout
    assert database.revision() == newest and len(database.copies()) == 1

    assert database.run("scripts/migrate.py").returncode == 0
    assert len(database.copies()) == 1


@needs_database
def test_a_failing_copy_leaves_the_database_as_it_was(database: Database) -> None:
    newest, previous = heads()
    assert database.run("-m", "alembic", "upgrade", previous).returncode == 0
    (database.data / "before-update").write_text("in the way", encoding="utf-8")

    refused = database.run("scripts/migrate.py")

    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert "Nothing was changed" in refused.stdout and "--without-copy" in refused.stdout
    assert database.revision() == previous

    by_hand = database.run("scripts/migrate.py", "--without-copy")
    assert by_hand.returncode == 0, by_hand.stdout + by_hand.stderr
    assert database.revision() == newest


@needs_database
def test_a_database_from_a_newer_version_is_not_copied_or_changed(database: Database) -> None:
    assert database.run("scripts/migrate.py").returncode == 0
    with psycopg.connect(database.plain) as conn:
        conn.execute("update alembic_version set version_num = '9999_from_the_future'")

    refused = database.run("scripts/migrate.py")

    assert refused.returncode == 1
    assert "newer version of the app" in refused.stdout
    assert database.copies() == []
