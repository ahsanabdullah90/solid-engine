"""End-to-end tests for the agent-board CLI, locking, hooks, and offline queue."""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tools.agent_board import board, config, git_ops

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(
    cwd: Path, *args: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return git_ops.run_git(list(args), cwd, env_extra=env_extra, check=True)


@pytest.fixture()
def two_clones(tmp_path: Path) -> dict[str, Path]:
    """Create a bare remote with main + agent-board and two clones (clone_a, clone_b)."""
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "--initial-branch=main")

    seed = tmp_path / "seed"
    _git(tmp_path, "clone", str(bare), str(seed))
    _git(seed, "config", "user.name", "Test User")
    _git(seed, "config", "user.email", "test@example.com")
    _git(seed, "checkout", "-b", "main")

    # Copy tools/ and .githooks/ into seed so hooks run identically to the real repo.
    shutil.copytree(REPO_ROOT / "tools", seed / "tools")
    shutil.copytree(REPO_ROOT / ".githooks", seed / ".githooks")
    (seed / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "initial main")
    _git(seed, "push", "-u", "origin", "main")

    # Create orphan agent-board branch with log.md and preserved .github/workflows/agent-board.yml.
    wf_dir = seed / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf_bytes = (REPO_ROOT / ".github" / "workflows" / "agent-board.yml").read_bytes()
    (wf_dir / "agent-board.yml").write_bytes(wf_bytes)
    wf_sha = _git(seed, "hash-object", "-w", ".github/workflows/agent-board.yml").stdout.strip()
    wf_tree = git_ops.run_git(
        ["mktree"], seed, input_text=f"100644 blob {wf_sha}\tagent-board.yml\n"
    ).stdout.strip()
    gh_tree = git_ops.run_git(
        ["mktree"], seed, input_text=f"040000 tree {wf_tree}\tworkflows\n"
    ).stdout.strip()

    commit_sha = git_ops.write_board_commit(
        seed,
        None,
        {},
        "# Agent Board Log\n\nInitialized.\n",
        [f"040000 tree {gh_tree}\t.github"],
        "init agent-board",
    )
    git_ops.push_board_commit(seed, commit_sha, "origin", "agent-board")

    clone_a = tmp_path / "clone_a"
    clone_b = tmp_path / "clone_b"
    _git(tmp_path, "clone", str(bare), str(clone_a))
    _git(tmp_path, "clone", str(bare), str(clone_b))
    for clone in (clone_a, clone_b):
        _git(clone, "config", "user.name", "Agent Test")
        _git(clone, "config", "user.email", "agent@example.com")

    return {"bare": bare, "clone_a": clone_a, "clone_b": clone_b}


def test_claim_schema_and_preserved_workflow(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    _git(clone_a, "checkout", "-b", "feat/sorting")
    t0 = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)

    claim = board.cmd_claim(
        clone_a,
        agent="Claude",
        task="Build sorting rules",
        areas=["backend/app/services", "backend\\tests\\"],
        now=t0,
    )
    assert claim["id"] == "2026-12-13-1800-claude-build-sorting-rules"
    assert claim["areas"] == ["backend/app/services", "backend/tests"]
    assert claim["state"] == "working"
    assert claim["takenOverFrom"] is None

    # Working tree must remain untouched.
    assert _git(clone_a, "status", "--porcelain").stdout.strip() == ""

    # Preserved .github/workflows/agent-board.yml must still exist on agent-board.
    ref = git_ops.fetch_board(clone_a, "origin", "agent-board")
    ls_tree = _git(clone_a, "ls-tree", "-r", "--name-only", ref).stdout.splitlines()
    assert ".github/workflows/agent-board.yml" in ls_tree
    assert f"claims/{claim['id']}.json" in ls_tree
    assert "log.md" in ls_tree


def test_overlap_refusal_and_shared_files(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    clone_b = two_clones["clone_b"]
    t0 = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)

    _git(clone_a, "checkout", "-b", "feat/a")
    board.cmd_claim(
        clone_a,
        agent="Claude",
        task="Backend services",
        areas=["backend/app", "STATUS.md"],
        now=t0,
    )

    _git(clone_b, "checkout", "-b", "feat/b")
    # Overlapping subpath must be refused and name the conflicting claim.
    with pytest.raises(board.BoardError, match="2026-12-13-1800-claude-backend-services"):
        board.cmd_claim(
            clone_b,
            agent="Codex",
            task="Nested service edit",
            areas=["backend/app/services"],
            now=t0,
        )

    # Non-overlapping path (even sharing prefix string 'backend/app2') + shared file must succeed.
    claim_b = board.cmd_claim(
        clone_b,
        agent="Codex",
        task="Other area + shared docs",
        areas=["backend/app2", "STATUS.md", "docs/ARCHITECTURE.md"],
        now=t0,
    )
    assert claim_b["agent"] == "Codex"


def test_racing_claims_one_winner_and_retry_on_disjoint(
    two_clones: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    clone_a = two_clones["clone_a"]
    clone_b = two_clones["clone_b"]
    t0 = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)

    _git(clone_a, "checkout", "-b", "feat/race-a")
    _git(clone_b, "checkout", "-b", "feat/race-b")

    real_push = git_ops.push_board_commit
    raced = {"done": False, "branch": "feat/race-a", "areas": ["frontend/src"]}

    def racing_push(cwd: Path, commit_sha: str, remote: str, board_branch: str) -> None:
        if not raced["done"] and cwd == clone_b:
            raced["done"] = True
            # Simulate clone_a winning the push race right before clone_b pushes.
            board.cmd_claim(
                clone_a,
                agent="Claude",
                task="Winner claim",
                areas=raced["areas"],
                branch=raced["branch"],
                now=t0,
            )
        real_push(cwd, commit_sha, remote, board_branch)

    monkeypatch.setattr(git_ops, "push_board_commit", racing_push)

    # 1) Overlapping race: clone_b retries, sees clone_a's claim, and is refused.
    with pytest.raises(board.BoardError, match="Area overlap"):
        board.cmd_claim(
            clone_b,
            agent="Cursor",
            task="Loser claim",
            areas=["frontend/src/pages"],
            now=t0,
        )

    # 2) Non-overlapping race: reset raced flag; clone_b retries and both land!
    raced["done"] = False
    raced["branch"] = "feat/race-a2"
    raced["areas"] = ["docs"]
    _git(clone_b, "checkout", "-b", "feat/race-b2")
    claim_b2 = board.cmd_claim(
        clone_b,
        agent="Cursor",
        task="Disjoint race",
        areas=["backend/tests"],
        now=t0,
    )
    assert claim_b2["branch"] == "feat/race-b2"


def test_beat_throttle_and_amber_timings(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    t0 = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)
    _git(clone_a, "checkout", "-b", "feat/beat")
    claim = board.cmd_claim(clone_a, agent="Antigravity", task="Long work", areas=["docs"], now=t0)

    # Within 45 minutes -> throttled.
    r1 = board.cmd_beat(clone_a, now=t0 + timedelta(minutes=20))
    assert r1["status"] == "throttled"

    # After 46 minutes -> pushed.
    r2 = board.cmd_beat(clone_a, now=t0 + timedelta(minutes=46))
    assert r2["status"] == "updated"

    # State change to waiting bypasses throttle immediately.
    r3 = board.cmd_beat(clone_a, state="waiting", now=t0 + timedelta(minutes=47))
    assert r3["status"] == "updated"
    assert r3["claim"]["state"] == "waiting"

    # Amber timing checks: working = 2h, waiting = 24h.
    working_claim = {**claim, "state": "working", "heartbeatAt": board.format_iso(t0)}
    assert board.compute_health(working_claim, t0 + timedelta(hours=1, minutes=59)) == "green"
    assert board.compute_health(working_claim, t0 + timedelta(hours=2, minutes=1)) == "amber"

    waiting_claim = {**claim, "state": "waiting", "heartbeatAt": board.format_iso(t0)}
    assert board.compute_health(waiting_claim, t0 + timedelta(hours=23)) == "green"
    assert board.compute_health(waiting_claim, t0 + timedelta(hours=24, minutes=1)) == "amber"


def test_takeover_rules(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    clone_b = two_clones["clone_b"]
    t0 = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)

    _git(clone_a, "checkout", "-b", "feat/stale")
    (clone_a / "work.txt").write_text("v1\n", encoding="utf-8")
    _git(clone_a, "add", "work.txt")
    old_ts = t0.strftime("%Y-%m-%dT%H:%M:%SZ")
    _git(
        clone_a,
        "commit",
        "-m",
        "initial work",
        env_extra={"GIT_AUTHOR_DATE": old_ts, "GIT_COMMITTER_DATE": old_ts},
    )
    _git(clone_a, "push", "-u", "origin", "feat/stale")

    claim = board.cmd_claim(
        clone_a, agent="Claude", task="Stale task", areas=["backend/app"], now=t0
    )

    # Green claim cannot be taken over.
    with pytest.raises(board.BoardError, match="green, not amber"):
        board.cmd_takeover(
            clone_b,
            claim_id=claim["id"],
            reason="Too early",
            agent="Codex",
            now=t0 + timedelta(minutes=30),
        )

    # Push a recent commit to feat/stale; even when claim is amber (>2h), takeover is refused.
    recent_ts = (t0 + timedelta(hours=2, minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (clone_a / "work.txt").write_text("v2\n", encoding="utf-8")
    _git(clone_a, "add", "work.txt")
    _git(
        clone_a,
        "commit",
        "-m",
        "forgot to beat",
        env_extra={"GIT_AUTHOR_DATE": recent_ts, "GIT_COMMITTER_DATE": recent_ts},
    )
    _git(clone_a, "push", "origin", "feat/stale")

    with pytest.raises(board.BoardError, match="had a commit"):
        board.cmd_takeover(
            clone_b,
            claim_id=claim["id"],
            reason="Looks stalled",
            agent="Codex",
            now=t0 + timedelta(hours=3),
        )

    # At +5h (both heartbeat and last commit > 2h old), takeover succeeds.
    new_claim = board.cmd_takeover(
        clone_b,
        claim_id=claim["id"],
        reason="Abandoned for 3h",
        agent="Codex",
        now=t0 + timedelta(hours=5),
    )
    assert new_claim["takenOverFrom"] == claim["id"]
    assert new_claim["branch"] == "feat/stale"


def test_release_and_sweep(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    clone_b = two_clones["clone_b"]
    t0 = datetime.now(UTC) + timedelta(seconds=5)

    # Claim branch at main tip with 0 commits: sweep must NOT auto-release it.
    _git(clone_a, "checkout", "-b", "feat/fresh")
    _git(clone_a, "push", "-u", "origin", "feat/fresh")
    fresh_claim = board.cmd_claim(
        clone_a, agent="Claude", task="Fresh branch", areas=["backend/app"], now=t0
    )
    sw0 = board.cmd_sweep(clone_b, now=t0 + timedelta(minutes=5))
    assert sw0["released"] == []

    # Now commit on feat/fresh and merge --no-ff into main.
    t1 = t0 + timedelta(minutes=10)
    t1_str = t1.strftime("%Y-%m-%dT%H:%M:%SZ")
    (clone_a / "feature.txt").write_text("done\n", encoding="utf-8")
    _git(clone_a, "add", "feature.txt")
    _git(
        clone_a,
        "commit",
        "-m",
        "finish feature",
        env_extra={"GIT_AUTHOR_DATE": t1_str, "GIT_COMMITTER_DATE": t1_str},
    )
    _git(clone_a, "checkout", "main")
    _git(
        clone_a,
        "merge",
        "--no-ff",
        "feat/fresh",
        "-m",
        "Merge branch 'feat/fresh'",
        env_extra={"GIT_AUTHOR_DATE": t1_str, "GIT_COMMITTER_DATE": t1_str},
    )
    _git(clone_a, "push", "origin", "main")

    # Create an unclaimed branch with a recent commit.
    _git(clone_b, "checkout", "-b", "feat/rogue")
    (clone_b / "rogue.txt").write_text("rogue\n", encoding="utf-8")
    _git(clone_b, "add", "rogue.txt")
    _git(
        clone_b,
        "commit",
        "-m",
        "rogue work",
        env_extra={"GIT_AUTHOR_DATE": t1_str, "GIT_COMMITTER_DATE": t1_str},
    )
    _git(clone_b, "push", "-u", "origin", "feat/rogue")

    sw1 = board.cmd_sweep(clone_b, now=t0 + timedelta(minutes=20))
    assert [c["id"] for c in sw1["released"]] == [fresh_claim["id"]]
    assert [u["branch"] for u in sw1["unclaimed"]] == ["feat/rogue"]

    # Manual release test.
    _git(clone_b, "checkout", "-b", "feat/manual")
    manual = board.cmd_claim(clone_b, agent="Human", task="Manual", areas=["frontend"], now=t0)
    rel = board.cmd_release(clone_b, claim_id=manual["id"], reason="done", now=t1)
    assert rel["status"] == "released"


def test_offline_queue_and_list(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    bare = two_clones["bare"]
    t0 = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)

    _git(clone_a, "checkout", "-b", "feat/offline")
    board.cmd_claim(clone_a, agent="Claude", task="Offline test", areas=["docs"], now=t0)

    # Break remote URL to simulate offline.
    _git(clone_a, "remote", "set-url", "origin", str(bare.parent / "missing-remote.git"))

    with pytest.raises(board.BoardError, match="Offline"):
        board.cmd_claim(
            clone_a,
            agent="Claude",
            task="Should fail",
            areas=["backend"],
            branch="feat/offline-2",
            now=t0,
        )

    # Beat and release queue cleanly into .git/agent-board-pending.json.
    q_beat = board.cmd_beat(clone_a, state="waiting", force=True, now=t0 + timedelta(hours=1))
    assert q_beat["status"] == "queued"
    q_rel = board.cmd_release(clone_a, reason="offline done", now=t0 + timedelta(hours=2))
    assert q_rel["status"] == "queued"

    # Offline list works from last fetched ref and shows pending count.
    listed = board.cmd_list(clone_a, now=t0 + timedelta(hours=1))
    assert listed["offline"] is True
    assert len(listed["pending"]) == 2

    # Restore remote and run next online command -> flushes pending queue.
    _git(clone_a, "remote", "set-url", "origin", str(bare))
    _git(clone_a, "checkout", "-b", "feat/online-again")
    board.cmd_claim(
        clone_a,
        agent="Claude",
        task="Flush pending",
        areas=["docs"],
        now=t0 + timedelta(hours=3),
    )
    assert board.load_pending(clone_a) == []


def test_hooks_block_unclaimed_and_auto_release_on_merge(
    two_clones: dict[str, Path],
) -> None:
    clone_a = two_clones["clone_a"]
    board.cmd_install_hooks(clone_a)

    _git(clone_a, "checkout", "-b", "feat/hooked")
    (clone_a / "hook.txt").write_text("hello\n", encoding="utf-8")
    _git(clone_a, "add", "hook.txt")

    # Unclaimed commit must be blocked by pre-commit hook and print claim command.
    blocked = git_ops.run_git(["commit", "-m", "unclaimed"], clone_a, check=False)
    assert blocked.returncode != 0
    assert "python -m tools.agent_board claim" in blocked.stderr

    # Claim branch, then commit from a subdirectory -> succeeds + post-commit hook runs.
    claim = board.cmd_claim(clone_a, agent="Claude", task="Hooked work", areas=["tools"])
    sub = clone_a / "tools"
    ok = git_ops.run_git(["commit", "-m", "claimed commit"], sub, check=False)
    assert ok.returncode == 0, ok.stderr

    # Merge into main -> post-merge hook sweeps and releases the claim.
    _git(clone_a, "checkout", "main")
    merged = git_ops.run_git(
        ["merge", "--no-ff", "feat/hooked", "-m", "Merge branch 'feat/hooked'"],
        clone_a,
        check=False,
    )
    assert merged.returncode == 0, merged.stderr

    listed = board.cmd_list(clone_a)
    active_ids = [c["id"] for c in listed["green"] + listed["amber"]]
    assert claim["id"] not in active_ids


def test_dropping_the_workflow_copy_keeps_claims_and_log(two_clones: dict[str, Path]) -> None:
    clone_a = two_clones["clone_a"]
    _git(clone_a, "checkout", "-b", "feat/sorting")
    claim = board.cmd_claim(clone_a, agent="Claude", task="Sorting", areas=["backend/app"])

    assert board.cmd_drop_board_workflow(clone_a) is True
    assert board.cmd_drop_board_workflow(clone_a) is False

    ref = git_ops.fetch_board(clone_a, "origin", "agent-board")
    ls_tree = _git(clone_a, "ls-tree", "-r", "--name-only", ref).stdout.splitlines()
    assert sorted(ls_tree) == [f"claims/{claim['id']}.json", "log.md"]


@pytest.mark.parametrize("shared", sorted(config.SHARED_FILES))
def test_a_shared_file_never_conflicts_and_its_neighbour_does(shared: str) -> None:
    assert board.areas_overlap([shared], [shared]) == []
    neighbour = f"{shared}.other"
    assert board.areas_overlap([neighbour], [neighbour]) == [(neighbour, neighbour)]
    folder = shared.rsplit("/", 1)[0] if "/" in shared else "."
    beside = f"{folder}/beside.txt".removeprefix("./")
    assert board.areas_overlap([beside], [beside]) == [(beside, beside)]
