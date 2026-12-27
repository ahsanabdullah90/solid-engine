"""restic, behind one module. Nothing else starts restic.

This module decides nothing about what may leave the computer: callers have already checked
that before they call it. The password travels only in the environment the caller passes,
never on the command line, and is removed from the output of a failed run.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence

# `user:password@` inside an address such as rest:https://user:password@host/repo
_ADDRESS_LOGIN = re.compile(r"(?<=://)[^/\s@]+@")


def available() -> bool:
    return shutil.which("restic") is not None


def _hide(text: str, env: Mapping[str, str]) -> str:
    password = env.get("RESTIC_PASSWORD")
    if password:
        text = text.replace(password, "***")
    return _ADDRESS_LOGIN.sub("***@", text)


def _run(
    repo: str, args: Sequence[str], *, env: Mapping[str, str], timeout: int
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["restic", "-r", repo, *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=dict(env),
    )
    if proc.returncode != 0:  # a good run is parsed by the caller, so it is left as it is
        proc.stdout = _hide(proc.stdout or "", env)
        proc.stderr = _hide(proc.stderr or "", env)
    return proc


def init(repo: str, *, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    return _run(repo, ["init"], env=env, timeout=300)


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
