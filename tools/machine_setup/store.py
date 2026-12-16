"""Share each computer's setup report on the `machine-setup` branch, so every computer and agent can see it.

The branch holds one small JSON file per computer: `machines/<name>.json`. It never touches `main`
and never holds secret values, only done / missing / unknown per step. Commits are made with git
plumbing, so the working tree and the current branch are left alone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tools.agent_board import git_ops

BRANCH = "machine-setup"
REMOTE = "origin"
MAX_PUSH_RETRIES = 3
SCHEMA = 1


def slug(name: str) -> str:
    """A safe file name for a computer label (letters, digits, dash, underscore, dot)."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")
    return cleaned or "unnamed-computer"


def _tree_lines(cwd: Path, treeish: str) -> list[str]:
    proc = git_ops.run_git(["ls-tree", treeish], cwd, check=False)
    if proc.returncode != 0:
        return []
    return [line for line in proc.stdout.splitlines() if line.strip()]


def fetch(cwd: Path, remote: str = REMOTE, branch: str = BRANCH) -> str | None:
    """Fetch the branch. Returns its ref, or None when it does not exist yet. Raises OfflineError."""
    remote_ref = f"refs/remotes/{remote}/{branch}"
    proc = git_ops.run_git(
        ["fetch", remote, f"+refs/heads/{branch}:{remote_ref}"], cwd, check=False
    )
    if proc.returncode == 0:
        return remote_ref
    stderr = proc.stderr.strip()
    if "couldn't find remote ref" in stderr.lower():
        return None
    if git_ops._is_offline_stderr(stderr):
        raise git_ops.OfflineError(stderr or "Remote is unreachable.")
    raise git_ops.GitError(stderr or f"Could not fetch '{branch}'.")


def read_reports(cwd: Path, ref: str | None) -> dict[str, dict[str, Any]]:
    """All computer reports on the branch, keyed by file name."""
    if not ref:
        return {}
    reports: dict[str, dict[str, Any]] = {}
    for line in _tree_lines(cwd, f"{ref}:machines"):
        meta, _, name = line.partition("\t")
        parts = meta.split()
        if len(parts) < 3 or parts[1] != "blob" or not name.endswith(".json"):
            continue
        raw = git_ops.run_git(["cat-file", "-p", parts[2]], cwd).stdout
        try:
            reports[name] = json.loads(raw)
        except json.JSONDecodeError:
            continue
    return reports


def _mktree(cwd: Path, entries: list[str]) -> str:
    entries = sorted(entries, key=lambda entry: entry.partition("\t")[2])
    text = "\n".join(entries) + "\n" if entries else ""
    return git_ops.run_git(["mktree"], cwd, input_text=text).stdout.strip()


def _commit(
    cwd: Path, parent_ref: str | None, report: dict[str, Any], message: str
) -> str:
    filename = f"{slug(report['machine'])}.json"
    blob = git_ops.run_git(
        ["hash-object", "-w", "--stdin"],
        cwd,
        input_text=json.dumps(report, indent=2, sort_keys=True) + "\n",
    ).stdout.strip()

    root_entries: list[str] = []
    machine_entries: list[str] = []
    if parent_ref:
        for line in _tree_lines(cwd, parent_ref):
            if line.partition("\t")[2] != "machines":
                root_entries.append(line)
        machine_entries = [
            line
            for line in _tree_lines(cwd, f"{parent_ref}:machines")
            if line.partition("\t")[2] != filename
        ]
    machine_entries.append(f"100644 blob {blob}\t{filename}")
    root_entries.append(f"040000 tree {_mktree(cwd, machine_entries)}\tmachines")
    tree = _mktree(cwd, root_entries)

    args = ["commit-tree", tree, "-m", message]
    if parent_ref:
        parent_sha = git_ops.run_git(["rev-parse", parent_ref], cwd).stdout.strip()
        args[2:2] = ["-p", parent_sha]
    return git_ops.run_git(
        args, cwd, env_extra=git_ops._author_env_fallback(cwd)
    ).stdout.strip()


def publish(
    cwd: Path, report: dict[str, Any], remote: str = REMOTE, branch: str = BRANCH
) -> str:
    """Write this computer's report to the branch (creating the branch the first time). Returns the commit."""
    for _ in range(MAX_PUSH_RETRIES):
        ref = fetch(cwd, remote, branch)
        current = read_reports(cwd, ref).get(f"{slug(report['machine'])}.json")
        if current and current.get("items") == report.get("items"):
            return git_ops.run_git(
                ["rev-parse", ref], cwd
            ).stdout.strip()  # nothing changed
        sha = _commit(cwd, ref, report, f"Setup report from {report['machine']}")
        try:
            git_ops.push_board_commit(cwd, sha, remote, branch)
            return sha
        except git_ops.PushRejectedError:
            continue
    raise git_ops.GitError(
        "Could not publish the report: the branch kept changing. Try again."
    )
