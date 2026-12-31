"""Load a database copy made on another computer, into this one's empty database.

Core. It is called with only the database running (app stopped), like the updater's copy.

- Refused when this computer's database already watches a folder or lists a file.
- The copy goes into a new database, is brought up to this version there, and has everything
  switched off that could act on the other computer's word, **before** it becomes the live one.
- The empty database it replaces is kept, never dropped.

Cloud AI is not switched off by a setting of its own: it is off because this computer has no key
yet and every folder is made private. Whoever adds keys or opens a folder to the cloud again is
asked for each of them by the screen, never here.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg.types.json import Json, Jsonb
from sqlalchemy.engine import make_url

from app import paths
from app.config import settings
from app.services import backup_folder, update_restore
from app.services.hashing import compute_sha256
from app.services.local_runtime import data_root, db_params

BACKEND_DIR = paths.PROGRAM_DIR / "backend"
MIGRATE_SECONDS = 30 * 60


class NewPcError(update_restore.UpdateRestoreError):
    """A plain-language reason the copy was not loaded. The live database is as it was."""


def load_copy(dump: Path) -> str:
    """Make the copy this computer's database. Returns the name the empty one is kept under."""
    with update_restore._plain_errors("Loading the copy"):
        live = str(db_params()["database"])
        _require_unused(live)
        _require_whole(dump)
        update_restore._require_room(data_root(), 10 * dump.stat().st_size)
        kept = f"{live[:30]}_empty_{datetime.now(UTC):%Y%m%d_%H%M%S_%f}"
        with update_restore._restored(dump, live) as name:
            revision = update_restore._contents(name)[0]
            _require_not_newer(revision)
            _bring_up_to_date(name)
            _switch_off(name, dump, kept)
            _carry_spending(live, name)
            _require_unused(live)  # again: the restore takes a while
            update_restore._swap(live, name, kept)
        return kept


# The day is the one the daily limit counts in (services/cost_guard.py).
_SPENT_TODAY = (
    "SELECT to_jsonb(u) FROM api_usage_logs u WHERE created_at >= date_trunc('day', now(), 'UTC')"
)


def _carry_spending(live: str, loaded: str) -> None:
    """What this computer spent on cloud AI today stays counted, so that loading a copy does not
    give the daily limit back. Never less than the higher of the two."""
    with update_restore._connect(live) as conn:
        there = conn.execute("SELECT to_regclass('public.api_usage_logs')").fetchone()
        rows = conn.execute(_SPENT_TODAY).fetchall() if there and there[0] else []
    if not rows:
        return
    with update_restore._connect(loaded, autocommit=False) as conn:
        for (row,) in rows:
            conn.execute(
                "INSERT INTO api_usage_logs "
                "SELECT * FROM jsonb_populate_record(NULL::api_usage_logs, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (Jsonb(row),),
            )
        conn.commit()


def _require_unused(live: str) -> None:
    with update_restore._connect(live) as conn:
        for table in ("watched_roots", "assets"):
            there = conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()
            if there and there[0] and conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():  # noqa: S608
                raise NewPcError(
                    "This computer already has folders or files. A copy from another "
                    "computer is only loaded into an empty installation."
                )


def _require_whole(dump: Path) -> None:
    try:
        recorded = dump.with_suffix(".dump.sha256").read_text(encoding="utf-8").split()[0]
    except (OSError, IndexError, ValueError) as exc:  # ValueError: it is not text
        raise NewPcError("This copy has no checksum file beside it, so it is not used.") from exc
    if not dump.is_file() or compute_sha256(dump) != recorded:
        raise NewPcError("This copy is damaged: it is not the file that was made.")


def _require_not_newer(revision: str) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    known = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
    if revision not in known:
        raise NewPcError(
            "This copy was made by a newer version of the app. Update this computer first."
        )


def _bring_up_to_date(database: str) -> None:
    url = make_url(settings.database_url).set(database=database)
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env={**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)},
        capture_output=True,
        timeout=MIGRATE_SECONDS,
        check=False,
    )
    if done.returncode != 0:  # its output can hold the connection text, so it is not repeated
        raise NewPcError("The copy could not be brought up to this version of the app.")


# Nothing here may act until the person says so: paths, folders, the backup place and every
# approval belong to the other computer.
_SWITCH_OFF = (
    "UPDATE watched_roots SET enabled = false, local_only = true",
    "UPDATE smart_rules SET enabled = false",
    "UPDATE backup_schedules SET enabled = false",
    "UPDATE action_proposals SET status = 'EXPIRED', decided_at = now() "
    "WHERE status IN ('PROPOSED', 'APPROVED')",
    "UPDATE move_sets SET status = 'STOPPED', "
    "detail = 'This list came from another computer.' "
    "WHERE status IN ('OPEN', 'RUNNING', 'UNDOING')",
    # A move cut off there is not finished here: its paths are the other computer's.
    "UPDATE audit_logs SET action_type = replace(action_type, '_PENDING', '_NOT_DONE'), "
    "reversible = false WHERE action_type LIKE '%\\_PENDING'",
    "DELETE FROM app_settings WHERE key IN ('backup_target_dir', 'backup_place_mark')",
    # Folders the other computer switched off with a drive: "Reconnect" must not turn them on.
    "UPDATE storage_volumes SET paused_root_ids = '[]'::jsonb",
    # What the other computer saw in the cloud is no reason to free space here.
    "UPDATE cloud_reconciliation_records SET safe_to_offload = false",
    # A cloud place of its own for every folder: the other computer keeps the old one.
    "UPDATE watched_roots SET cloud_place = left(replace(gen_random_uuid()::text, '-', ''), 8)",
    # Its uploads are history here: none lets this computer replace a cloud copy.
    "UPDATE audit_logs SET action_type = 'CLOUD_UPLOAD_ELSEWHERE', "
    "details = coalesce(details, '{}'::jsonb) "
    """|| '{"was": "CLOUD_UPLOAD_VERIFIED"}'::jsonb """
    "WHERE action_type = 'CLOUD_UPLOAD_VERIFIED'",
    "UPDATE system_incidents SET resolved_at = now(), "
    """context = context || '{"closed": "Came from another computer."}'::jsonb """
    "WHERE resolved_at IS NULL",
)


def _switch_off(database: str, dump: Path, kept: str) -> None:
    with update_restore._connect(database, autocommit=False) as conn:
        for statement in _SWITCH_OFF:
            conn.execute(statement)
        # "Pause everything", with no folder to switch on again by "Resume".
        _set(conn, "watcher_global_pause", [])
        # A backup folder of its own. Written, not removed: with none, the first use would take
        # over a repository found at the top of the chosen place, which can be the other PC's.
        folder = {
            "folder": backup_folder._new_folder_name(),
            "machine": backup_folder.machine_fingerprint(),
            "top_repository": "",
        }
        _set(conn, backup_folder.INSTALL_KEY, folder)
        _set(conn, "private_categories_stay_local", True)
        row = conn.execute("SELECT value FROM app_settings WHERE key = 'workload'").fetchone()
        _set(conn, "workload", {**(row[0] if row else {}), "approval_mode": "manual"})
        made = datetime.fromtimestamp(dump.stat().st_mtime, UTC).isoformat()
        conn.execute(
            "INSERT INTO audit_logs (id, action_type, details, reversible, created_at) "
            "VALUES (gen_random_uuid(), 'LOADED_ON_NEW_COMPUTER', %s, false, now())",
            (Json({"copy": dump.name, "copy_date": made, "kept_database": kept}),),
        )
        conn.commit()


def _set(conn: psycopg.Connection, key: str, value: object) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (%s, %s, now()) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        (key, Json(value)),
    )
