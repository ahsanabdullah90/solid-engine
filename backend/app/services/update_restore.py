"""Copy the database before an update, and put that copy back if the update fails.

Core. The updater calls it (``app.update_run``), with only the database running (app stopped).

- The copy is made by database_copy.copy_before_update(), in the same folder as the copies the
  start-up makes before it changes the database, under "<schema revision>-update".
- It counts only after it was restored into a throwaway database and read back. What was read
  (schema revision and rows per table) is written beside it. Only a copy with that record can
  be put back.
- Putting a copy back restores it into a new database, compares it with that record, and then
  swaps the two names in one transaction, so a power cut leaves either the old name or the new
  one, never neither. The database the failed update left is kept, never dropped.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql

from app.services.database_copy import CopyFailed, copy_before_update, update_copies_dir
from app.services.hashing import compute_sha256
from app.services.local_runtime import data_root, db_params, pg_binary, postgres_path

SPARE_BYTES = 500 * 1024**2
_NOTE_SUFFIX = ".update.json"
_SWAP_TRIES = 5


class UpdateRestoreError(RuntimeError):
    """A plain-language reason the copy could not be made or put back. A live database remains."""


@dataclass(frozen=True)
class UpdateCopy:
    dump: str
    sha256: str
    database: str
    revision: str
    tables: dict[str, int]
    database_bytes: int


@contextlib.contextmanager
def _plain_errors(doing: str) -> Iterator[None]:
    try:
        yield
    except subprocess.TimeoutExpired as exc:
        raise UpdateRestoreError(f"{doing} took too long and was stopped.") from exc
    except (psycopg.Error, OSError) as exc:
        raise UpdateRestoreError(f"{doing} failed: {exc}") from exc


def take_copy() -> UpdateCopy:
    """Dump the live database, prove the dump by restoring it, and record what it holds."""
    with _plain_errors("Copying the database"):
        live = str(db_params()["database"])
        size = _database_bytes(live)
        revision = _contents(live)[0]
        folder = update_copies_dir()
        folder.mkdir(parents=True, exist_ok=True)
        _require_room(folder, 2 * size)  # the dump, and the database that proves it
        for part in folder.glob(f"*/db_snapshots/*{_NOTE_SUFFIX}.tmp"):
            part.unlink(missing_ok=True)  # our own half-written record
        # A dump is named to the second: never write over a copy made in this one.
        while any(folder.glob(f"*/db_snapshots/*{datetime.now(UTC):%Y-%m-%d_%H%M%S}.*")):
            time.sleep(0.2)
        made: list[UpdateCopy] = []

        def prove(dump: Path) -> None:
            with _restored(dump, live) as name:
                restored_revision, tables = _contents(name)
            digest = compute_sha256(dump)
            copy = UpdateCopy(str(dump), str(digest), live, restored_revision, tables, size)
            _write_note(dump, copy)
            made.append(copy)

        try:
            # Its own folder: a copy the start-up makes of the same version does not replace it.
            copy_before_update(f"{revision}-update", size, prove=prove)
        except CopyFailed as exc:
            raise UpdateRestoreError(f"The database could not be copied: {exc}") from exc
        for note in folder.glob(f"*/db_snapshots/*{_NOTE_SUFFIX}"):
            if not note.with_name(note.name.removesuffix(_NOTE_SUFFIX) + ".dump").exists():
                note.unlink(missing_ok=True)  # our own record of a copy that was just pruned
        return made[0]


def restore_copy(dump: Path) -> str:
    """Put a copy back as the live database. Returns the name the replaced database is kept under."""
    with _plain_errors("Putting the copy back"):
        live = str(db_params()["database"])
        copy = _checked(dump, live)
        _require_room(data_root(), copy.database_bytes)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        kept = f"{live[:30]}_failed_{stamp}"
        with _restored(dump, live) as name:
            if _contents(name) != (copy.revision, copy.tables):
                raise UpdateRestoreError(
                    "The restored copy does not hold what was recorded for it."
                )
            _swap(live, name, kept)
        return kept


def _checked(dump: Path, live: str) -> UpdateCopy:
    """The record of a copy, after making sure the copy is the right one and undamaged."""
    try:
        copy = UpdateCopy(**json.loads(_note_path(dump).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as exc:
        raise UpdateRestoreError("This file has no record of an update copy.") from exc
    if copy.database != live:
        raise UpdateRestoreError("This copy belongs to another database.")
    every = update_copies_dir().glob(f"*/db_snapshots/*{_NOTE_SUFFIX}")
    notes = sorted(every, key=lambda p: p.stat().st_mtime)
    if not notes or notes[-1] != _note_path(dump):
        raise UpdateRestoreError(
            "A newer copy exists. Putting back an older one would lose what happened since."
        )
    if not dump.is_file() or compute_sha256(dump) != copy.sha256:
        raise UpdateRestoreError(
            "The copy is missing or damaged: it is not the file that was made."
        )
    return copy


def _note_path(dump: Path) -> Path:
    return dump.with_name(dump.name.removesuffix(".dump") + _NOTE_SUFFIX)


def _write_note(dump: Path, copy: UpdateCopy) -> None:
    """Written aside and moved into place, so a cut cannot leave half a record."""
    note = _note_path(dump)
    part = note.with_name(note.name + ".tmp")
    with part.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(copy)))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, note)


def _require_room(folder: Path, needed: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed + SPARE_BYTES:
        raise UpdateRestoreError(
            f"Not enough free space: {(needed + SPARE_BYTES) // 1024**2} MB are needed, "
            f"{free // 1024**2} MB are free."
        )


def _connect(database: str, *, autocommit: bool = True) -> psycopg.Connection:
    p = db_params()
    return psycopg.connect(
        host=str(p["host"]),
        port=int(p["port"]),
        user=str(p["user"]),
        password=str(p["password"]),
        dbname=database,
        connect_timeout=10,
        autocommit=autocommit,
    )


def _database_bytes(database: str) -> int:
    with _connect("postgres") as conn:
        row = conn.execute("SELECT pg_database_size(%s::name)", (database,)).fetchone()
    return int(row[0]) if row else 0


def _contents(database: str) -> tuple[str, dict[str, int]]:
    """The schema revision and the rows of every table: what a copy must hold."""
    with _connect(database) as conn:
        names = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"
        ).fetchall()
        tables = {}
        for (table,) in names:
            query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            row = conn.execute(query).fetchone()
            tables[table] = int(row[0]) if row else 0
        if "alembic_version" not in tables:
            raise UpdateRestoreError("The copy has no schema revision: it is not this app's data.")
        revision = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    if revision is None:
        raise UpdateRestoreError("The copy has no schema revision: it is not this app's data.")
    return str(revision[0]), tables


@contextlib.contextmanager
def _restored(dump: Path, live: str) -> Iterator[str]:
    """A new database holding the dump. Dropped on leaving, unless it was renamed meanwhile."""
    prefix = f"{live[:30]}_restoring_"
    with _connect("postgres") as conn:
        # Our own half-restored databases, left by a cut. The dump they came from still exists.
        left = conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)", (prefix,)
        ).fetchall()
        for (old,) in left:
            _drop(conn, old)
        name = prefix + datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        _pg_restore(dump, name)
        yield name
    finally:
        # A server that is gone must not hide why; the next try clears what is left.
        with contextlib.suppress(psycopg.Error), _connect("postgres") as conn:
            _drop(conn, name)


def _drop(conn: psycopg.Connection, database: str) -> None:
    query = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
    conn.execute(query.format(sql.Identifier(database)))


def _pg_restore(dump: Path, database: str) -> None:
    binary = pg_binary("pg_restore") or shutil.which("pg_restore")
    if binary is None:
        raise UpdateRestoreError("pg_restore is not available.")
    p = db_params()
    command = [binary, "-h", str(p["host"]), "-p", str(p["port"]), "-U", str(p["user"])]
    command += [
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "-d",
        database,
        postgres_path(dump),
    ]
    env = {**os.environ, "PGPASSWORD": str(p["password"])}
    proc = subprocess.run(command, check=False, capture_output=True, timeout=3600, env=env)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[-300:]
        raise UpdateRestoreError(f"The copy could not be restored: {detail}")


def _swap(live: str, restored: str, kept: str) -> None:
    """Rename live to ``kept`` and the restored database to live, both or neither."""
    rename = sql.SQL("ALTER DATABASE {} RENAME TO {}")
    with _connect("postgres", autocommit=False) as conn:
        for attempt in range(_SWAP_TRIES):
            try:
                conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname IN (%s, %s) AND pid <> pg_backend_pid()",
                    (live, restored),
                )
                conn.execute(rename.format(sql.Identifier(live), sql.Identifier(kept)))
                conn.execute(rename.format(sql.Identifier(restored), sql.Identifier(live)))
                conn.commit()
                return
            except psycopg.errors.ObjectInUse as exc:
                conn.rollback()
                if attempt == _SWAP_TRIES - 1:
                    raise UpdateRestoreError(
                        "Another program keeps connecting to the database. Close it and retry."
                    ) from exc
                time.sleep(1)
