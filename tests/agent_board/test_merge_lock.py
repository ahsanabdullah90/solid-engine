"""Tests for the merge lock (locks/merge.json on the agent-board branch)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.agent_board.test_board import _git, two_clones  # noqa: F401
from tools.agent_board import __main__ as cli
from tools.agent_board import board, git_ops

T0 = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


def _board_files(clone: Path) -> list[str]:
    ref = git_ops.fetch_board(clone, "origin", "agent-board")
    return _git(clone, "ls-tree", "-r", "--name-only", ref).stdout.splitlines()


def _board_log(clone: Path) -> str:
    ref = git_ops.fetch_board(clone, "origin", "agent-board")
    return git_ops.read_board_state(clone, ref)[1]


def test_take_refuse_and_release(two_clones: dict[str, Path]) -> None:  # noqa: F811
    clone_a, clone_b = two_clones["clone_a"], two_clones["clone_b"]

    assert board.cmd_merge_lock_status(clone_a, now=T0)["health"] == "free"

    lock = board.cmd_merge_lock_take(
        clone_a, agent="claude", pr=12, branch="feat/a", agent_name="Worker 1", now=T0
    )
    assert lock == {
        "holder": "Claude",
        "agentName": "Worker 1",
        "pr": 12,
        "branch": "feat/a",
        "takenAt": "2026-12-16T09:00:00Z",
        "heartbeatAt": "2026-12-16T09:00:00Z",
        "minutes": 15,
        "takenOverFrom": None,
    }
    assert "locks/merge.json" in _board_files(clone_a)

    # A second take, from another clone, is refused and names holder, PR and age.
    with pytest.raises(
        board.BoardError,
        match=r"Claude \(Worker 1\) for PR #12 on 'feat/a', last heartbeat 10 min ago",
    ):
        board.cmd_merge_lock_take(
            clone_b,
            agent="Codex",
            pr=13,
            branch="feat/b",
            now=T0 + timedelta(minutes=10),
        )

    status = board.cmd_merge_lock_status(clone_b, now=T0 + timedelta(minutes=10))
    assert status["health"] == "green"
    assert status["lock"]["pr"] == 12

    # Release by a non-holder is refused, by branch or by PR.
    with pytest.raises(board.BoardError, match="Not the holder"):
        board.cmd_merge_lock_release(clone_b, branch="feat/b", now=T0)
    with pytest.raises(board.BoardError, match="Not the holder"):
        board.cmd_merge_lock_release(clone_b, pr=13, now=T0)

    # The holder's PR number releases it, from any clone.
    res = board.cmd_merge_lock_release(clone_b, pr="#12", reason="merged", now=T0)
    assert res["status"] == "released"
    assert "locks/merge.json" not in _board_files(clone_a)
    assert board.cmd_merge_lock_status(clone_a, now=T0)["health"] == "free"

    log = _board_log(clone_a)
    assert "**merge-lock take** by Claude (Worker 1) for PR #12 on `feat/a`" in log
    assert "**merge-lock release** by Claude for PR #12 on `feat/a` (merged)" in log

    with pytest.raises(board.BoardError, match="already free"):
        board.cmd_merge_lock_release(clone_a, branch="feat/a", now=T0)


def test_beat_amber_and_takeover(two_clones: dict[str, Path]) -> None:  # noqa: F811
    clone_a, clone_b = two_clones["clone_a"], two_clones["clone_b"]
    board.cmd_merge_lock_take(clone_a, agent="Claude", pr=12, branch="feat/a", now=T0)

    t_green = T0 + timedelta(minutes=15)
    assert board.cmd_merge_lock_status(clone_b, now=t_green)["health"] == "green"
    with pytest.raises(board.BoardError, match="merge lock is green"):
        board.cmd_merge_lock_takeover(
            clone_b, agent="Codex", pr=13, branch="feat/b", reason="stuck", now=t_green
        )

    # Only the holder can beat; a beat keeps it green.
    with pytest.raises(board.BoardError, match="Not the holder"):
        board.cmd_merge_lock_beat(clone_b, branch="feat/b", now=t_green)
    beat = board.cmd_merge_lock_beat(clone_a, branch="feat/a", now=t_green)
    assert beat["heartbeatAt"] == "2026-12-16T09:15:00Z"
    assert beat["minutes"] == 15
    later = t_green + timedelta(minutes=15)
    assert board.cmd_merge_lock_status(clone_b, now=later)["health"] == "green"

    # Longer than its minutes after the last beat it turns amber and can be taken over.
    t_amber = later + timedelta(seconds=1)
    status = board.cmd_merge_lock_status(clone_b, now=t_amber)
    assert status["health"] == "amber"
    listed = board.cmd_list(clone_b, now=t_amber)
    assert listed["mergeLock"]["health"] == "amber"

    with pytest.raises(board.BoardError, match="--reason"):
        board.cmd_merge_lock_takeover(
            clone_b, agent="Codex", pr=13, branch="feat/b", reason=" ", now=t_amber
        )
    lock = board.cmd_merge_lock_takeover(
        clone_b,
        agent="Codex",
        pr=13,
        branch="feat/b",
        reason="no heartbeat",
        now=t_amber,
    )
    assert lock["holder"] == "Codex"
    assert lock["pr"] == 13
    assert lock["takenOverFrom"] == "Claude PR #12 on feat/a"
    assert "**merge-lock takeover** by Codex for PR #13" in _board_log(clone_a)

    # The old holder can no longer release it.
    with pytest.raises(board.BoardError, match="Not the holder"):
        board.cmd_merge_lock_release(clone_a, branch="feat/a", now=t_amber)


@pytest.mark.parametrize(
    ("stored", "lapses_after"),
    [(90, 90), (None, 15), ("60", 15), (600, 15), (True, 15)],
)
def test_lock_lapses_after_its_own_minutes(stored: object, lapses_after: int) -> None:
    """A lock written without the field, or with an unusable one, counts as 15 minutes."""
    lock = {"holder": "Claude", "pr": 1, "branch": "a", "heartbeatAt": "2026-12-16T09:00:00Z"}
    if stored is not None:
        lock["minutes"] = stored
    at = T0 + timedelta(minutes=lapses_after)
    assert board.compute_lock_health(lock, at) == "green"
    assert board.compute_lock_health(lock, at + timedelta(seconds=1)) == "amber"


def test_take_with_minutes(two_clones: dict[str, Path]) -> None:  # noqa: F811
    clone_a, clone_b = two_clones["clone_a"], two_clones["clone_b"]
    for wrong in (0, 91):
        with pytest.raises(board.BoardError, match="--minutes must be from 1 to 90"):
            board.cmd_merge_lock_take(
                clone_a, agent="Claude", pr=12, branch="feat/a", minutes=wrong, now=T0
            )
    assert board.cmd_merge_lock_status(clone_a, now=T0)["health"] == "free"

    board.cmd_merge_lock_take(clone_a, agent="Claude", pr=12, branch="feat/a", minutes=90, now=T0)
    with pytest.raises(board.BoardError, match="taken over after 90 min"):
        board.cmd_merge_lock_takeover(
            clone_b,
            agent="Codex",
            pr=13,
            branch="feat/b",
            reason="stuck",
            now=T0 + timedelta(minutes=60),
        )


def test_holder_can_lengthen_its_lock(two_clones: dict[str, Path]) -> None:  # noqa: F811
    clone_a, clone_b = two_clones["clone_a"], two_clones["clone_b"]
    board.cmd_merge_lock_take(clone_a, agent="Claude", pr=12, branch="feat/a", now=T0)
    with pytest.raises(board.BoardError, match="--minutes must be from 1 to 90"):
        board.cmd_merge_lock_beat(clone_a, branch="feat/a", minutes=91, now=T0)
    assert board.cmd_merge_lock_beat(clone_a, branch="feat/a", minutes=60, now=T0)["minutes"] == 60

    def _take_over(after: timedelta) -> dict:
        return board.cmd_merge_lock_takeover(
            clone_b, agent="Codex", pr=13, branch="feat/b", reason="stuck", now=T0 + after
        )

    with pytest.raises(board.BoardError, match="merge lock is green"):
        _take_over(timedelta(minutes=30))
    assert _take_over(timedelta(minutes=60, seconds=1))["holder"] == "Codex"


def test_racing_takes_one_winner(
    two_clones: dict[str, Path],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clone_a, clone_b = two_clones["clone_a"], two_clones["clone_b"]
    real_push = git_ops.push_board_commit
    raced = {"done": False}

    def racing_push(cwd: Path, commit_sha: str, remote: str, board_branch: str) -> None:
        if not raced["done"] and cwd == clone_b:
            raced["done"] = True
            # clone_a takes the lock after clone_b fetched the board, before it pushes.
            board.cmd_merge_lock_take(clone_a, agent="Claude", pr=12, branch="feat/a", now=T0)
        real_push(cwd, commit_sha, remote, board_branch)

    monkeypatch.setattr(git_ops, "push_board_commit", racing_push)

    with pytest.raises(board.BoardError, match="held by Claude for PR #12"):
        board.cmd_merge_lock_take(clone_b, agent="Codex", pr=13, branch="feat/b", now=T0)

    assert raced["done"]
    status = board.cmd_merge_lock_status(clone_b, now=T0)
    assert status["lock"]["holder"] == "Claude"
    assert status["lock"]["pr"] == 12


def test_lock_leaves_claims_log_and_workflow_alone(
    two_clones: dict[str, Path],  # noqa: F811
) -> None:
    clone_a, clone_b = two_clones["clone_a"], two_clones["clone_b"]
    _git(clone_a, "checkout", "-b", "feat/a")
    claim = board.cmd_claim(clone_a, agent="Claude", task="Lock test", areas=["tools"], now=T0)
    before = _board_files(clone_a)

    board.cmd_merge_lock_take(clone_b, agent="Codex", pr=7, branch="feat/b", now=T0)
    # Claim commands keep the lock; lock commands keep the claims.
    board.cmd_beat(clone_a, force=True, now=T0 + timedelta(minutes=5))
    assert board.cmd_merge_lock_status(clone_a, now=T0)["lock"]["pr"] == 7
    board.cmd_merge_lock_release(clone_b, branch="feat/b", now=T0)

    after = _board_files(clone_a)
    assert after == before
    assert ".github/workflows/agent-board.yml" in after
    assert f"claims/{claim['id']}.json" in after
    log = _board_log(clone_a)
    assert "Initialized." in log
    assert f"**claim** `{claim['id']}`" in log
    # Merge-lock lines do not show up as finished claims in `list`.
    assert all("merge-lock" not in line for line in board.cmd_list(clone_a)["done"])

    # Working tree untouched by board writes.
    assert _git(clone_a, "status", "--porcelain").stdout.strip() == ""


def test_offline_take_and_release_fail_clearly(
    two_clones: dict[str, Path],  # noqa: F811
) -> None:
    clone_a = two_clones["clone_a"]
    board.cmd_merge_lock_take(clone_a, agent="Claude", pr=12, branch="feat/a", now=T0)
    _git(clone_a, "remote", "set-url", "origin", str(two_clones["bare"]) + "-gone")

    with pytest.raises(board.BoardError, match="Offline: merge lock still held"):
        board.cmd_merge_lock_release(clone_a, branch="feat/a", now=T0)
    with pytest.raises(board.BoardError, match="You do not hold it"):
        board.cmd_merge_lock_take(clone_a, agent="Claude", pr=14, branch="feat/c", now=T0)
    # Nothing was queued for later.
    assert board.load_pending(clone_a) == []
    status = board.cmd_merge_lock_status(clone_a, now=T0)
    assert status["offline"] is True
    assert status["lock"]["pr"] == 12


def test_cli_merge_lock(
    two_clones: dict[str, Path],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    clone_a = two_clones["clone_a"]
    _git(clone_a, "checkout", "-b", "feat/cli")
    assert cli.main(["merge-lock", "status"], cwd=clone_a) == 0
    assert "Merge lock: free" in capsys.readouterr().out

    assert cli.main(["merge-lock", "take", "--agent", "Claude", "--pr", "21"], cwd=clone_a) == 0
    assert "Merge lock taken for PR #21 on 'feat/cli'" in capsys.readouterr().out

    assert cli.main(["list"], cwd=clone_a) == 0
    out = capsys.readouterr().out
    assert "Merge lock (green): Claude for PR #21 on 'feat/cli'" in out

    assert cli.main(["merge-lock", "take", "--agent", "Codex", "--pr", "22"], cwd=clone_a) == 1
    assert "Merge lock is held by Claude" in capsys.readouterr().err

    assert cli.main(["merge-lock", "beat"], cwd=clone_a) == 0
    assert cli.main(["merge-lock", "release", "--reason", "done"], cwd=clone_a) == 0
    assert "Merge lock released (was PR #21)" in capsys.readouterr().out
