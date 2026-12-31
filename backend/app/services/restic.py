"""restic, behind one module. Nothing else starts restic.

This module decides nothing about what may leave the computer: callers have already checked
that before they call it. The password travels only in the environment the caller passes,
never on the command line, and is removed from what a failed or timed-out run shows.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from app.services import long_run, tool_output


def available() -> bool:
    return shutil.which("restic") is not None


def _hide(text: str, env: Mapping[str, str]) -> str:
    password = env.get("RESTIC_PASSWORD")
    if password:
        text = text.replace(password, "***")
    return tool_output.hide_logins(text)


def _run(
    repo: str, args: Sequence[str], *, env: Mapping[str, str], timeout: int
) -> subprocess.CompletedProcess[str]:
    return tool_output.run(
        ["restic", "-r", repo, *args],
        hide=lambda text: _hide(text, env),
        timeout=timeout,
        env=dict(env),
    )


def _run_long(
    repo: str, args: Sequence[str], *, env: Mapping[str, str], **options: Any
) -> subprocess.CompletedProcess[str]:
    """As `_run` for a job of hours: ended at once when the app closes (`long_run.Ended`)."""
    proc = long_run.run(["restic", "-r", repo, *args], env=env, encoding="utf-8", **options)
    if proc.returncode != 0:
        proc.stdout = _hide(proc.stdout, env)
        proc.stderr = _hide(proc.stderr, env)
    return proc


def init(repo: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return _run(repo, ["init"], env=env, timeout=300)


def cat_config(repo: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """Succeeds when there is a repository at `repo` and the password opens it."""
    return _run(repo, ["cat", "config"], env=env, timeout=300)


def backup(
    repo: str,
    paths: Sequence[str],
    *,
    exclude_paths: Sequence[str],
    tags: Sequence[str],
    exclude_patterns: Sequence[str],
    env: Mapping[str, str],
    on_progress: Callable[[dict], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Upload `paths` as one snapshot. May take hours; `long_run.Ended` if it had to be ended.

    The caller must already have checked that these files may go to this repository
    (private files, encrypted copies only at a cloud place, the owner's consent).
    """
    args = ["backup", "--json"]
    for path in exclude_paths:
        args.extend(["--exclude", path])
    for tag in tags:
        args.extend(["--tag", tag])
    for pattern in exclude_patterns:
        args.extend(["--exclude", pattern])
    args.extend(paths)

    def line(text: str) -> tuple | None:
        if '"status"' not in text:
            return None
        try:
            said = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(said, dict) or said.get("message_type") != "status":
            return None
        if on_progress:
            on_progress(said)
        return (said.get("files_done"), said.get("bytes_done"), said.get("total_bytes"))

    return _run_long(
        repo,
        args,
        env={**env, "RESTIC_PROGRESS_FPS": "0.2"},
        on_line=line,
        stall=long_run.STALL_SECONDS,
    )


def unlock(repo: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """Remove stale locks only (a process of this PC that is gone). Never `--remove-all`."""
    return _run(repo, ["unlock"], env=env, timeout=300)


def check(
    repo: str, *, read_data_subset: str, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    args = ["check", f"--read-data-subset={read_data_subset}"]
    return _run_long(repo, args, env=env, limit=4 * 3600)


def stats(repo: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return _run(repo, ["stats", "--mode", "raw-data", "--json"], env=env, timeout=300)


def restore_dry_run(
    repo: str, snapshot_id: str, *, target: str, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    args = ["restore", snapshot_id, "--target", target, "--dry-run"]
    return _run_long(repo, args, env=env, limit=4 * 3600)


def ls(
    repo: str, snapshot_id: str, paths: Sequence[str], *, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    """Each of `paths` that the snapshot holds, and what lies directly in it, as JSON lines."""
    return _run(repo, ["ls", "--json", snapshot_id, *paths], env=env, timeout=600)


# Reading another computer's repository: "--no-lock" so that nothing at all is written into it.
def find(repo: str, pattern: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """Every file called like `pattern`, in every snapshot, as JSON."""
    return _run(repo, ["find", "--no-lock", "--json", pattern], env=env, timeout=600)


def restore_files(
    repo: str,
    snapshot_id: str,
    names: Sequence[str],
    *,
    target: str,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    """Write the files of one snapshot that have these names below `target`."""
    args = ["restore", snapshot_id, "--no-lock", "--target", target]
    for name in names:
        args.extend(["--include", name])
    return _run_long(repo, args, env=env, limit=4 * 3600)
