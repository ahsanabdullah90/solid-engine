"""Low-level git plumbing and branch inspection helpers for agent_board."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class GitError(RuntimeError):
    """Base error for git command failures."""


class OfflineError(GitError):
    """Raised when the git remote is unreachable or offline."""


class PushRejectedError(GitError):
    """Raised when a git push is rejected due to a non-fast-forward race."""


_OFFLINE_PATTERNS: tuple[str, ...] = (
    "could not resolve host",
    "unable to access",
    "could not read from remote",
    "connection refused",
    "connection timed out",
    "timed out",
    "network is unreachable",
    "temporary failure in name resolution",
    "does not appear to be a git repository",
    "no such file or directory",
    "failed to connect",
)

_REJECTED_PATTERNS: tuple[str, ...] = (
    "[rejected]",
    "non-fast-forward",
    "fetch first",
    "failed to push some refs",
    "cannot lock ref",
    "stale info",
)


def _is_offline_stderr(stderr: str) -> bool:
    lower = stderr.lower()
    return any(pattern in lower for pattern in _OFFLINE_PATTERNS)


def _is_rejected_stderr(stderr: str) -> bool:
    lower = stderr.lower()
    return any(pattern in lower for pattern in _REJECTED_PATTERNS)


def run_git(
    args: list[str],
    cwd: Path,
    *,
    input_text: str | None = None,
    env_extra: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a git command with UTF-8 I/O."""
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        input=input_text.encode("utf-8") if input_text is not None else None,
        capture_output=True,
        env=env,
        check=False,
    )
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    result = subprocess.CompletedProcess(
        proc.args, proc.returncode, stdout=stdout, stderr=stderr
    )
    if check and result.returncode != 0:
        msg = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"git {' '.join(args)} failed"
        )
        raise GitError(msg)
    return result


def repo_root(cwd: Path) -> Path:
    """Return the top-level working tree directory."""
    proc = run_git(["rev-parse", "--show-toplevel"], cwd)
    return Path(proc.stdout.strip()).resolve()


def git_common_dir(cwd: Path) -> Path:
    """Return the shared .git directory (works across worktrees)."""
    proc = run_git(["rev-parse", "--git-common-dir"], cwd)
    raw = Path(proc.stdout.strip())
    if not raw.is_absolute():
        raw = (cwd / raw).resolve()
    return raw


def current_branch(cwd: Path) -> str | None:
    """Return the current branch short name, or None if HEAD is detached."""
    proc = run_git(["symbolic-ref", "--short", "HEAD"], cwd, check=False)
    if proc.returncode != 0:
        return None
    branch = proc.stdout.strip()
    return branch or None


def ref_exists(cwd: Path, ref: str) -> bool:
    """Return True if the given git ref resolves."""
    proc = run_git(["rev-parse", "--verify", "--quiet", ref], cwd, check=False)
    return proc.returncode == 0


def resolve_board_ref(cwd: Path, remote: str, board_branch: str) -> str | None:
    """Return the best available ref for the board branch."""
    remote_ref = f"refs/remotes/{remote}/{board_branch}"
    if ref_exists(cwd, remote_ref):
        return remote_ref
    local_ref = f"refs/heads/{board_branch}"
    if ref_exists(cwd, local_ref):
        return local_ref
    return None


def fetch_board(cwd: Path, remote: str, board_branch: str) -> str:
    """Fetch the board branch from remote and return its remote tracking ref."""
    remote_ref = f"refs/remotes/{remote}/{board_branch}"
    proc = run_git(
        ["fetch", remote, f"refs/heads/{board_branch}:{remote_ref}"],
        cwd,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip()
        if _is_offline_stderr(stderr):
            raise OfflineError(stderr or "Remote is unreachable.")
        raise GitError(
            stderr
            or f"Could not fetch '{board_branch}' from '{remote}'. "
            "Has the orphan branch been created and pushed?"
        )
    return remote_ref


def fetch_remote_branches(cwd: Path, remote: str) -> bool:
    """Best-effort fetch of remote heads; returns False if offline or failed."""
    proc = run_git(
        ["fetch", remote, f"+refs/heads/*:refs/remotes/{remote}/*"],
        cwd,
        check=False,
    )
    return proc.returncode == 0


def read_board_state(
    cwd: Path, ref: str
) -> tuple[dict[str, dict[str, Any]], str, list[str]]:
    """Read claims/*.json, log.md, and preserved root entries from a board ref.

    Other root entries, such as the workflow and locks/ (see read_merge_lock),
    come back untouched in the preserved list.
    """
    tree_proc = run_git(["ls-tree", ref], cwd)
    preserved_entries: list[str] = []
    has_claims = False
    has_log = False

    for line in tree_proc.stdout.splitlines():
        if not line.strip():
            continue
        meta, _, name = line.partition("\t")
        if name == "claims":
            has_claims = True
        elif name == "log.md":
            has_log = True
        else:
            preserved_entries.append(line)

    log_md = ""
    if has_log:
        log_md = run_git(["cat-file", "-p", f"{ref}:log.md"], cwd).stdout

    claims: dict[str, dict[str, Any]] = {}
    if has_claims:
        claims_tree = run_git(["ls-tree", f"{ref}:claims"], cwd)
        for line in claims_tree.stdout.splitlines():
            if not line.strip():
                continue
            meta, _, name = line.partition("\t")
            parts = meta.split()
            if len(parts) < 3 or parts[1] != "blob" or not name.endswith(".json"):
                continue
            sha = parts[2]
            raw = run_git(["cat-file", "-p", sha], cwd).stdout
            claims[name] = json.loads(raw)

    return claims, log_md, preserved_entries


LOCKS_DIR: str = "locks"
MERGE_LOCK_FILE: str = "merge.json"


def read_merge_lock(cwd: Path, ref: str) -> dict[str, Any] | None:
    """Return the merge lock stored at locks/merge.json on a board ref, or None if free."""
    proc = run_git(
        ["cat-file", "-p", f"{ref}:{LOCKS_DIR}/{MERGE_LOCK_FILE}"], cwd, check=False
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    data = json.loads(proc.stdout)
    return data if isinstance(data, dict) else None


def with_merge_lock(
    cwd: Path, preserved_entries: list[str], lock: dict[str, Any] | None
) -> list[str]:
    """Return root entries with locks/merge.json set to lock, or removed when None.

    Every other root entry, and any other file under locks/, is kept as it is.
    """
    root_entries: list[str] = []
    lock_entries: list[str] = []
    for entry in preserved_entries:
        meta, _, name = entry.partition("\t")
        if name != LOCKS_DIR:
            root_entries.append(entry)
            continue
        parts = meta.split()
        if len(parts) < 3 or parts[1] != "tree":
            continue
        for line in run_git(["ls-tree", parts[2]], cwd).stdout.splitlines():
            if line.strip() and line.partition("\t")[2] != MERGE_LOCK_FILE:
                lock_entries.append(line)

    if lock is not None:
        payload = json.dumps(lock, indent=2) + "\n"
        blob_sha = run_git(
            ["hash-object", "-w", "--stdin"], cwd, input_text=payload
        ).stdout.strip()
        lock_entries.append(f"100644 blob {blob_sha}\t{MERGE_LOCK_FILE}")

    if lock_entries:
        lock_entries.sort(key=lambda entry: entry.partition("\t")[2])
        tree_sha = run_git(
            ["mktree"], cwd, input_text="\n".join(lock_entries) + "\n"
        ).stdout.strip()
        root_entries.append(f"040000 tree {tree_sha}\t{LOCKS_DIR}")
    return root_entries


def _author_env_fallback(cwd: Path) -> dict[str, str]:
    """Provide fallback author/committer env vars only if git user config is missing."""
    name_proc = run_git(["config", "user.name"], cwd, check=False)
    email_proc = run_git(["config", "user.email"], cwd, check=False)
    env_extra: dict[str, str] = {}
    if name_proc.returncode != 0 or not name_proc.stdout.strip():
        env_extra["GIT_AUTHOR_NAME"] = "Agent Board"
        env_extra["GIT_COMMITTER_NAME"] = "Agent Board"
    if email_proc.returncode != 0 or not email_proc.stdout.strip():
        env_extra["GIT_AUTHOR_EMAIL"] = "agent-board@local"
        env_extra["GIT_COMMITTER_EMAIL"] = "agent-board@local"
    return env_extra


def write_board_commit(
    cwd: Path,
    parent_ref: str | None,
    claims_by_filename: dict[str, dict[str, Any]],
    log_md: str,
    preserved_entries: list[str],
    message: str,
) -> str:
    """Create a board commit via git plumbing without touching the working tree."""
    root_entries: list[str] = list(preserved_entries)

    log_sha = run_git(
        ["hash-object", "-w", "--stdin"],
        cwd,
        input_text=log_md,
    ).stdout.strip()
    root_entries.append(f"100644 blob {log_sha}\tlog.md")

    if claims_by_filename:
        claim_entries: list[str] = []
        for filename in sorted(claims_by_filename):
            payload = json.dumps(claims_by_filename[filename], indent=2) + "\n"
            blob_sha = run_git(
                ["hash-object", "-w", "--stdin"],
                cwd,
                input_text=payload,
            ).stdout.strip()
            claim_entries.append(f"100644 blob {blob_sha}\t{filename}")
        claims_tree_sha = run_git(
            ["mktree"],
            cwd,
            input_text="\n".join(claim_entries) + "\n",
        ).stdout.strip()
        root_entries.append(f"040000 tree {claims_tree_sha}\tclaims")

    root_entries.sort(key=lambda entry: entry.partition("\t")[2])
    root_tree_sha = run_git(
        ["mktree"],
        cwd,
        input_text="\n".join(root_entries) + "\n",
    ).stdout.strip()

    commit_args = ["commit-tree", root_tree_sha]
    if parent_ref:
        parent_sha = run_git(["rev-parse", parent_ref], cwd).stdout.strip()
        commit_args.extend(["-p", parent_sha])
    commit_args.extend(["-m", message])

    commit_sha = run_git(
        commit_args,
        cwd,
        env_extra=_author_env_fallback(cwd),
    ).stdout.strip()
    return commit_sha


def push_board_commit(
    cwd: Path, commit_sha: str, remote: str, board_branch: str
) -> None:
    """Push a plumbing commit to the remote board branch and update local tracking ref."""
    proc = run_git(
        ["push", remote, f"{commit_sha}:refs/heads/{board_branch}"],
        cwd,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or proc.stdout.strip()
        if _is_offline_stderr(stderr):
            raise OfflineError(stderr or "Remote is unreachable.")
        if _is_rejected_stderr(stderr):
            raise PushRejectedError(stderr or "Board push rejected due to race.")
        raise GitError(stderr or "Failed to push board commit.")

    run_git(
        ["update-ref", f"refs/remotes/{remote}/{board_branch}", commit_sha],
        cwd,
    )


def _branch_candidate_refs(cwd: Path, branch: str, remote: str) -> list[str]:
    candidates = [f"refs/remotes/{remote}/{branch}", f"refs/heads/{branch}"]
    return [ref for ref in candidates if ref_exists(cwd, ref)]


def latest_branch_commit_time(cwd: Path, branch: str, remote: str) -> int | None:
    """Return the latest committer epoch timestamp across remote/local refs for branch."""
    timestamps: list[int] = []
    for ref in _branch_candidate_refs(cwd, branch, remote):
        proc = run_git(["log", "-n", "1", "--format=%ct", ref], cwd, check=False)
        if proc.returncode == 0 and proc.stdout.strip().isdigit():
            timestamps.append(int(proc.stdout.strip()))
    return max(timestamps) if timestamps else None


def _resolve_main_refs(cwd: Path, main_branch: str, remote: str) -> list[str]:
    refs: list[str] = []
    for ref in (f"refs/heads/{main_branch}", f"refs/remotes/{remote}/{main_branch}"):
        if ref_exists(cwd, ref):
            refs.append(ref)
    return refs


def _resolve_main_ref(cwd: Path, main_branch: str, remote: str) -> str | None:
    refs = _resolve_main_refs(cwd, main_branch, remote)
    return refs[0] if refs else None


def _parse_iso_epoch(iso_str: str) -> int:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp())


def _merge_mentions_branch(
    cwd: Path,
    main_ref: str,
    branch: str,
    since_epoch: int,
    tip_sha: str | None = None,
) -> bool:
    proc = run_git(
        [
            "log",
            main_ref,
            f"--since={since_epoch - 5}",
            "--merges",
            "--format=%P%x00%s",
        ],
        cwd,
        check=False,
    )
    if proc.returncode != 0:
        return False

    needle_quotes = f"'{branch}'"
    needle_space = f"branch {branch}"
    needle_slash = f"/{branch}"
    for line in proc.stdout.splitlines():
        parents_str, _, subject = line.partition("\x00")
        if tip_sha and tip_sha in parents_str.split():
            return True
        if (
            needle_quotes in subject
            or needle_space in subject
            or subject.endswith(needle_slash)
        ):
            return True
    return False


def is_branch_merged(
    cwd: Path,
    branch: str,
    started_at: str,
    main_branch: str,
    remote: str,
) -> bool:
    """Return True if branch was merged into main after the claim started."""
    main_refs = _resolve_main_refs(cwd, main_branch, remote)
    if not main_refs:
        return False

    started_epoch = _parse_iso_epoch(started_at)
    refs = _branch_candidate_refs(cwd, branch, remote)

    if not refs:
        return any(
            _merge_mentions_branch(cwd, main_ref, branch, started_epoch)
            for main_ref in main_refs
        )

    for main_ref in main_refs:
        main_sha = run_git(["rev-parse", main_ref], cwd).stdout.strip()
        for ref in refs:
            tip_sha = run_git(["rev-parse", ref], cwd).stdout.strip()
            anc = run_git(
                ["merge-base", "--is-ancestor", tip_sha, main_ref],
                cwd,
                check=False,
            )
            if anc.returncode != 0:
                continue
            tip_epoch_raw = run_git(
                ["log", "-n", "1", "--format=%ct", tip_sha], cwd, check=False
            ).stdout.strip()
            tip_epoch = int(tip_epoch_raw) if tip_epoch_raw.isdigit() else 0
            # Guard: a freshly created branch still sitting on main must not auto-release.
            if tip_sha == main_sha:
                if tip_epoch > started_epoch:
                    return True
                continue
            if tip_epoch >= started_epoch:
                return True
            if _merge_mentions_branch(
                cwd, main_ref, branch, started_epoch, tip_sha=tip_sha
            ):
                return True

    return False


def find_unclaimed_branches(
    cwd: Path,
    active_branches: set[str],
    now_epoch: int,
    main_branch: str,
    board_branch: str,
    remote: str,
    lookback_seconds: int,
) -> list[dict[str, str]]:
    """Return unmerged branches with commits in the lookback window and no active claim."""
    main_ref = _resolve_main_ref(cwd, main_branch, remote)
    proc = run_git(
        [
            "for-each-ref",
            "--format=%(refname)%00%(objectname:short)%00%(committerdate:unix)%00%(authorname)%00%(subject)",
            f"refs/remotes/{remote}",
            "refs/heads",
        ],
        cwd,
        check=False,
    )
    if proc.returncode != 0:
        return []

    by_branch: dict[str, tuple[int, dict[str, str]]] = {}
    remote_prefix = f"refs/remotes/{remote}/"
    local_prefix = "refs/heads/"

    for line in proc.stdout.splitlines():
        parts = line.split("\x00")
        if len(parts) < 5:
            continue
        refname, short_sha, epoch_str, author, subject = parts[:5]
        if refname.startswith(remote_prefix):
            branch = refname[len(remote_prefix) :]
        elif refname.startswith(local_prefix):
            branch = refname[len(local_prefix) :]
        else:
            continue

        if branch in ("HEAD", main_branch, board_branch) or branch in active_branches:
            continue
        if not epoch_str.isdigit():
            continue
        commit_epoch = int(epoch_str)
        if now_epoch - commit_epoch > lookback_seconds:
            continue

        if main_ref:
            anc = run_git(
                ["merge-base", "--is-ancestor", refname, main_ref],
                cwd,
                check=False,
            )
            if anc.returncode == 0:
                continue

        committed_iso = datetime.fromtimestamp(commit_epoch, tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        existing = by_branch.get(branch)
        if existing is None or commit_epoch > existing[0]:
            by_branch[branch] = (
                commit_epoch,
                {
                    "branch": branch,
                    "commit": short_sha,
                    "author": author,
                    "committedAt": committed_iso,
                    "subject": subject,
                },
            )

    results = [item[1] for item in by_branch.values()]
    results.sort(key=lambda item: item["committedAt"], reverse=True)
    return results
