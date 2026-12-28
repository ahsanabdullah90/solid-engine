"""The verified database copy. Core: it also runs before a data move and a relocation."""

from __future__ import annotations

import contextlib
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.services.hashing import compute_sha256
from app.services.local_runtime import db_params, pg_dump_command, pg_restore_list_command

DB_CONTAINER = ""  # legacy parameter kept for pg_dump_command/pg_restore_list_command signatures
DB_DUMP_PATTERN = "solid_engine_*.dump"


def prune_old_snapshots(snapshot_dir: Path, keep_latest: int = 14) -> list[str]:
    """Delete .dump snapshots (and their .sha256) beyond the newest keep_latest.

    These are the app's own redundant database copies, not user files, so the zero-hard-delete
    rule (user files, quarantine, vault) does not apply. Callers must only prune after the newest
    dump has been verified.
    """
    dumps = sorted(
        snapshot_dir.glob("solid_engine_*.dump"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    removed: list[str] = []
    for old_dump in dumps[keep_latest:]:
        old_dump.unlink(missing_ok=True)
        old_dump.with_suffix(".dump.sha256").unlink(missing_ok=True)
        removed.append(old_dump.name)
    return removed


def pg_restore_list(dump_path: Path) -> tuple[bool, str]:
    """Ask pg_restore to read the archive's table of contents (does not touch any database)."""
    cmd = pg_restore_list_command(DB_CONTAINER)
    if cmd is None:
        return (
            False,
            "pg_restore is not available. Install the local database extra or PostgreSQL client tools.",
        )
    with dump_path.open("rb") as fh:
        proc = subprocess.run(cmd, check=False, stdin=fh, capture_output=True, timeout=300)
    if proc.returncode != 0:
        return False, (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
    entries = sum(
        1
        for line in proc.stdout.decode("utf-8", "replace").splitlines()
        if line and line[0].isdigit()
    )
    return True, f"Archive readable: {entries} restore entries."


def backup_postgres_db(
    target_dir: str | Path,
    *,
    container_name: str = DB_CONTAINER,
    pg_user: str | None = None,
    pg_db: str | None = None,
    keep_latest: int = 14,
) -> dict[str, Any]:
    """Create a PostgreSQL custom-format dump, verify it, and only then delete older dumps."""
    # Default to the database the app is actually connected to (DATABASE_URL).
    params = db_params()
    user = pg_user or str(params["user"])
    dbname = pg_db or str(params["database"])
    snap_dir = Path(target_dir).expanduser().resolve() / "db_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    dump_path = snap_dir / f"solid_engine_{stamp}.dump"

    command = pg_dump_command(user, dbname, container_name)
    if command is None:
        return {
            "status": "failed",
            "error": "pg_dump is not available. Install the local database extra or PostgreSQL client tools.",
        }
    cmd, env = command
    try:
        result = _dump_and_verify(cmd, env, dump_path)
    except BaseException:
        # Our own half-made copy, never a user asset. Left behind, the next good run would count
        # it among the copies to keep and delete an older good one in its place.
        with contextlib.suppress(OSError):
            dump_path.unlink(missing_ok=True)
            dump_path.with_suffix(".dump.sha256").unlink(missing_ok=True)
        raise
    if result["status"] == "ok":
        result["pruned_old_dumps"] = prune_old_snapshots(snap_dir, keep_latest=keep_latest)
    return result


def _dump_and_verify(cmd: list[str], env: dict[str, str] | None, dump_path: Path) -> dict[str, Any]:
    with dump_path.open("wb") as out_f:
        proc = subprocess.run(
            cmd, check=False, stdout=out_f, stderr=subprocess.PIPE, timeout=300, env=env
        )

    if proc.returncode != 0 or not dump_path.exists() or dump_path.stat().st_size == 0:
        dump_path.unlink(missing_ok=True)  # our own half-written file, never a user asset
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return {"status": "failed", "error": err or f"pg_dump exited with code {proc.returncode}"}

    sha = compute_sha256(dump_path)
    if sha:
        dump_path.with_suffix(".dump.sha256").write_text(
            f"{sha}  {dump_path.name}\n", encoding="utf-8"
        )

    verified, verify_detail = pg_restore_list(dump_path) if sha else (False, "Hash not written.")
    result: dict[str, Any] = {
        "status": "ok",
        "dump_path": str(dump_path),
        "size_bytes": dump_path.stat().st_size,
        "sha256": sha,
        "verified": verified,
        "verify_detail": verify_detail,
        "pruned_old_dumps": [],
    }
    if not verified:
        # Keep every older dump: the new one cannot be trusted yet.
        result["status"] = "warning"
    return result
