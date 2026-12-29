"""The copy taken before an update, and putting it back, against a real database."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url

from app.config import settings
from app.services import database_copy, update_restore

pytestmark = pytest.mark.skipif(
    not os.getenv("RUN_DB_TESTS"), reason="needs a throwaway database (RUN_DB_TESTS=1)"
)


def _names(prefix: str) -> list[str]:
    with update_restore._connect("postgres") as conn:
        rows = conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s) ORDER BY 1", (prefix,)
        ).fetchall()
    return [r[0] for r in rows]


def _run(database: str, *statements: str) -> list:
    with update_restore._connect(database) as conn:
        rows: list = []
        for statement in statements:
            cursor = conn.execute(statement)
            rows = cursor.fetchall() if cursor.description else []
    return rows


def _notes(database: str) -> list[str]:
    return [r[0] for r in _run(database, "SELECT body FROM note ORDER BY 1")]


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A small database of its own, standing in for the app's."""
    name = f"upd_{uuid.uuid4().hex[:8]}_test"
    url = make_url(settings.database_url).set(database=name)
    monkeypatch.setattr(settings, "database_url", url.render_as_string(hide_password=False))
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    with update_restore._connect("postgres") as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    _run(
        name,
        "CREATE EXTENSION IF NOT EXISTS vector",
        "CREATE TABLE alembic_version (version_num text)",
        "INSERT INTO alembic_version VALUES ('0001')",
        "CREATE TABLE note (body text, meaning vector(3))",
        "INSERT INTO note VALUES ('before the update', '[1,2,3]')",
    )
    yield name
    with update_restore._connect("postgres") as conn:
        for database in _names(name):
            update_restore._drop(conn, database)


def _folder(revision: str = "0001") -> Path:
    return database_copy.update_copies_dir() / f"{revision}-update" / "db_snapshots"


def _update_goes_wrong(database: str) -> None:
    _run(
        database,
        "UPDATE alembic_version SET version_num = '0002'",
        "ALTER TABLE note ADD COLUMN extra text",
        "INSERT INTO note (body) VALUES ('after the update')",
        "CREATE TABLE checkpoints (id int)",
    )


def test_the_copy_is_put_back_and_the_replaced_database_is_kept(live: str) -> None:
    copy = update_restore.take_copy()
    _update_goes_wrong(live)

    kept = update_restore.restore_copy(Path(copy.dump))

    assert _notes(live) == ["before the update"]
    assert _run(live, "SELECT version_num FROM alembic_version") == [("0001",)]
    assert _run(live, "SELECT to_regclass('checkpoints')") == [(None,)]
    assert _notes(kept) == ["after the update", "before the update"]
    assert _names(live) == [live, kept]  # no half-restored database is left
    assert Path(copy.dump).parent == _folder()
    assert database_copy.update_copies() == [Path(copy.dump)]  # the start-up counts it too
    assert (copy.database, copy.revision, copy.tables) == (
        live,
        "0001",
        {"alembic_version": 1, "note": 1},
    )


def test_open_connections_do_not_stop_the_swap(live: str) -> None:
    copy = update_restore.take_copy()
    _update_goes_wrong(live)
    stray = update_restore._connect(live, autocommit=False)
    stray.execute("SELECT * FROM note")

    update_restore.restore_copy(Path(copy.dump))

    assert _notes(live) == ["before the update"]
    with pytest.raises(psycopg.OperationalError):
        stray.execute("SELECT 1")
    stray.close()


def test_a_cut_between_the_two_renames_changes_nothing(
    live: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = update_restore.take_copy()
    _update_goes_wrong(live)
    execute = psycopg.Connection.execute

    def cut(self: psycopg.Connection, query: object, *args: object, **kwargs: object) -> object:
        text = query.as_string(self) if isinstance(query, sql.Composed) else str(query)
        if text.startswith("ALTER DATABASE") and "_restoring_" in text.split(" RENAME")[0]:
            pid = self.info.backend_pid
            with update_restore._connect("postgres") as other:
                execute(other, "SELECT pg_terminate_backend(%s)", (pid,))
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", cut)
    with pytest.raises(update_restore.UpdateRestoreError, match="Putting the copy back"):
        update_restore.restore_copy(Path(copy.dump))
    monkeypatch.setattr(psycopg.Connection, "execute", execute)

    assert _notes(live) == ["after the update", "before the update"]
    assert not [n for n in _names(live) if "_failed_" in n]
    update_restore.restore_copy(Path(copy.dump))  # and it can simply be tried again
    assert _notes(live) == ["before the update"]


def test_a_half_restored_database_from_a_cut_is_cleared(live: str) -> None:
    copy = update_restore.take_copy()
    _run("postgres", f'CREATE DATABASE "{live}_restoring_20260101_000000_000000"')

    update_restore.restore_copy(Path(copy.dump))

    assert not [n for n in _names(live) if "_restoring_" in n]


@pytest.mark.parametrize("step", ["copy", "restore"])
def test_no_room_is_refused_before_anything_changes(
    live: str, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    copy = update_restore.take_copy() if step == "restore" else None
    full = SimpleNamespace(free=10 * 1024**2)
    monkeypatch.setattr(update_restore.shutil, "disk_usage", lambda _: full)

    with pytest.raises(update_restore.UpdateRestoreError, match="free space"):
        update_restore.restore_copy(Path(copy.dump)) if copy else update_restore.take_copy()

    assert _names(live) == [live]


def test_a_restore_that_fails_half_way_leaves_the_live_database(
    live: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = update_restore.take_copy()
    _update_goes_wrong(live)
    failing = shutil.which("false")
    if failing is None:
        pytest.skip("no program that only fails")
    monkeypatch.setattr(update_restore, "pg_binary", lambda _: failing)

    with pytest.raises(update_restore.UpdateRestoreError, match="could not be restored"):
        update_restore.restore_copy(Path(copy.dump))

    assert _notes(live) == ["after the update", "before the update"]
    assert _names(live) == [live]


@pytest.mark.parametrize("wrong", ["damaged", "other_database", "no_record", "other_contents"])
def test_a_wrong_or_damaged_copy_is_refused(live: str, wrong: str) -> None:
    copy = update_restore.take_copy()
    _update_goes_wrong(live)
    dump = Path(copy.dump)
    note = update_restore._note_path(dump)
    record = json.loads(note.read_text(encoding="utf-8"))
    if wrong == "damaged":
        data = bytearray(dump.read_bytes())
        data[len(data) // 2] ^= 0xFF
        dump.write_bytes(bytes(data))
    elif wrong == "other_database":
        note.write_text(json.dumps({**record, "database": "someone_else"}), encoding="utf-8")
    elif wrong == "no_record":
        note.unlink()
    else:
        note.write_text(json.dumps({**record, "tables": {"note": 9}}), encoding="utf-8")

    with pytest.raises(update_restore.UpdateRestoreError):
        update_restore.restore_copy(dump)

    assert _notes(live) == ["after the update", "before the update"]
    assert _names(live) == [live]


def test_only_the_newest_copy_can_be_put_back_and_three_versions_are_kept(live: str) -> None:
    copies = []
    for number in range(1, 6):
        _run(live, f"UPDATE alembic_version SET version_num = '000{number}'")
        copies.append(update_restore.take_copy())
    again = update_restore.take_copy()  # a second try of the same update replaces its copy

    kept = [Path(c.dump) for c in (again, copies[-2], copies[-3])]
    assert database_copy.update_copies() == kept
    notes = database_copy.update_copies_dir().glob("*/db_snapshots/*.update.json")
    assert len(list(notes)) == database_copy.UPDATE_COPIES_KEPT
    with pytest.raises(update_restore.UpdateRestoreError, match="newer copy"):
        update_restore.restore_copy(Path(copies[-2].dump))


def test_the_start_ups_own_copy_does_not_replace_a_proven_one(live: str) -> None:
    copy = update_restore.take_copy()
    database_copy.copy_before_update("0001", 1000)  # as scripts/migrate.py does
    _update_goes_wrong(live)

    update_restore.restore_copy(Path(copy.dump))

    assert _notes(live) == ["before the update"]


def test_a_copy_that_cannot_be_restored_does_not_count(
    live: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = update_restore.take_copy()
    contents = update_restore._contents

    def unprovable(database: str) -> tuple[str, dict[str, int]]:
        if "_restoring_" in database:
            raise update_restore.UpdateRestoreError("The copy has no schema revision.")
        return contents(database)

    monkeypatch.setattr(update_restore, "_contents", unprovable)

    with pytest.raises(update_restore.UpdateRestoreError, match="revision"):
        update_restore.take_copy()

    assert Path(good.dump).is_file()  # not replaced by one that is not proven
    assert len(list(_folder().glob("*.unverified.dump"))) == 1
    assert database_copy.update_copies() == [Path(good.dump)]
    assert _names(live) == [live]


@pytest.mark.parametrize("cut", ["timeout", "record"])
def test_a_copy_cut_short_does_not_count(
    live: str, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    good = update_restore.take_copy()

    def stop_short(*_: object) -> None:
        if cut == "timeout":
            raise subprocess.TimeoutExpired("pg_restore", 3600)
        raise OSError("the disk went away")

    if cut == "timeout":
        monkeypatch.setattr(update_restore, "_pg_restore", stop_short)
    else:
        monkeypatch.setattr(update_restore.os, "replace", stop_short)
    match = "took too long" if cut == "timeout" else "disk went away"
    with pytest.raises(update_restore.UpdateRestoreError, match=match):
        update_restore.take_copy()

    folder = Path(good.dump).parent
    assert Path(good.dump).is_file()
    assert [p.name.endswith(".unverified.dump") for p in folder.glob("*.dump")].count(False) == 1
    assert _names(live) == [live]


def test_a_dump_left_without_a_record_is_never_put_back(live: str) -> None:
    update_restore.take_copy()
    leftover = _folder() / "solid_engine_2999-01-01_000000.dump"  # as a power cut would leave it
    leftover.write_bytes(b"never proven")
    (_folder() / "solid_engine_2999-01-01_000000.update.json.tmp").write_text("{")
    with pytest.raises(update_restore.UpdateRestoreError, match="no record"):
        update_restore.restore_copy(leftover)

    newest = update_restore.take_copy()

    assert list(_folder().glob("*.dump")) == [Path(newest.dump)]
    assert not list(_folder().glob("*.tmp"))
