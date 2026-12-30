"""restic, behind one module. Nothing else starts restic.

This module decides nothing about what may leave the computer: callers have already checked
that before they call it. The password travels only in the environment the caller passes,
never on the command line, and is removed from what a failed or timed-out run shows.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Mapping, Sequence

from app.services import tool_output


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
) -> subprocess.CompletedProcess[str]:
    """Upload `paths` as one snapshot.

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
    return _run(repo, args, env=env, timeout=900)


def check(
    repo: str, *, read_data_subset: str, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    return _run(repo, ["check", f"--read-data-subset={read_data_subset}"], env=env, timeout=900)


def stats(repo: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return _run(repo, ["stats", "--mode", "raw-data", "--json"], env=env, timeout=300)


def restore_dry_run(
    repo: str, snapshot_id: str, *, target: str, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    args = ["restore", snapshot_id, "--target", target, "--dry-run"]
    return _run(repo, args, env=env, timeout=900)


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
    return _run(repo, args, env=env, timeout=900)
