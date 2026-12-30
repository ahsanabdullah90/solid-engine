"""Bring the database up to this version of the app, after a verified copy of it.

Both launchers call this before the app starts.

Usage (from backend/):  python scripts/migrate.py [--without-copy]

Nothing to do, or a new empty database: no copy. Otherwise the database is copied and the copy
checked first; if that fails the database is left as it is. ``--without-copy`` is for a person to
type when no copy can be made; no launcher passes it.

Exit codes: 0 done; 3 no copy could be made and nothing was changed; 1 anything else.
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

COPY_FAILED = 3


def alembic_config():
    from alembic.config import Config

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return config


def database_state() -> tuple[set[str], bool, int]:
    """The database's revisions, whether it holds any table yet, and its size in bytes."""
    import psycopg

    from app.services.local_runtime import db_params

    p = db_params()
    with psycopg.connect(
        host=str(p["host"]),
        port=int(p["port"]),
        user=str(p["user"]),
        password=str(p["password"]),
        dbname=str(p["database"]),
        connect_timeout=10,
    ) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "select table_name from information_schema.tables where table_schema='public'"
            )
        }
        revisions = set()
        if "alembic_version" in tables:
            revisions = {r[0] for r in conn.execute("select version_num from alembic_version")}
        size = conn.execute("select pg_database_size(current_database())").fetchone()
    return revisions, bool(tables), int(size[0]) if size else 0


def main(argv: list[str]) -> int:
    if argv not in ([], ["--without-copy"]):
        print(__doc__)
        return 2
    from app import move_state

    if reason := move_state.clone_refusal():
        print(f"ERROR: {reason}")
        return 1
    import psycopg
    from alembic.script import ScriptDirectory

    from alembic import command
    from app.db import words
    from app.services import database_copy, local_runtime

    config = alembic_config()
    script = ScriptDirectory.from_config(config)
    try:
        if argv:  # typed by hand, maybe with nothing running yet
            print(local_runtime.start_postgres())
        current, has_tables, size = database_state()
    except (psycopg.Error, local_runtime.LocalRuntimeError) as exc:
        print(f"ERROR: the database could not be read: {exc}")
        return 1
    if current == set(script.get_heads()):
        return 0
    if current - {revision.revision for revision in script.walk_revisions()}:
        print(
            "ERROR: this database was made by a newer version of the app, so this version cannot "
            "use it. Update the app (git pull) and start again. The database was not changed."
        )
        return 1
    if has_tables and not argv:
        print(
            "Copying the database before this update changes it. A large database can take "
            "several minutes...",
            flush=True,
        )
        try:
            copy = database_copy.copy_before_update(
                "+".join(sorted(current)) or "unversioned", size
            )
        except database_copy.CopyFailed as exc:
            python = ".venv\\Scripts\\python.exe" if sys.platform == "win32" else ".venv/bin/python"
            print(
                f"ERROR: the database could not be copied first: {exc}\n"
                "Nothing was changed. Fix what it says above (often: free some disk space) and "
                "start again.\nTo update without a copy (not advised), run this in the backend "
                f"folder, then start again:\n  {python} scripts/migrate.py --without-copy"
            )
            return COPY_FAILED
        print(f"Copy of the database from before this update: {copy}")
    try:
        command.upgrade(config, "head")
    except words.NotEnoughRoom as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
