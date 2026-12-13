"""Mocked HTTP tests for the Notion agent-board mirror."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tools.agent_board import git_ops, notion_sync


def _setup_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git_ops.run_git(["init", "--initial-branch=main"], repo)
    git_ops.run_git(["config", "user.name", "Tester"], repo)
    git_ops.run_git(["config", "user.email", "tester@example.com"], repo)
    (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
    git_ops.run_git(["add", "."], repo)
    git_ops.run_git(["commit", "-m", "init"], repo)

    # Create an unclaimed branch ahead of main.
    git_ops.run_git(["checkout", "-b", "feat/unclaimed"], repo)
    (repo / "u.txt").write_text("u\n", encoding="utf-8")
    git_ops.run_git(["add", "u.txt"], repo)
    git_ops.run_git(["commit", "-m", "unclaimed work"], repo)
    git_ops.run_git(["checkout", "main"], repo)

    # Create local agent-board ref with one active claim.
    claims = {
        "2026-12-13-1800-claude-test.json": {
            "id": "2026-12-13-1800-claude-test",
            "agent": "Claude",
            "agentName": "session-1",
            "task": "Build mirror",
            "branch": "feat/mirror",
            "worktree": "",
            "areas": ["tools/agent_board"],
            "state": "working",
            "startedAt": "2026-12-13T18:00:00Z",
            "heartbeatAt": "2026-12-13T18:10:00Z",
            "link": "not-a-valid-url",
            "takenOverFrom": None,
        }
    }
    sha = git_ops.write_board_commit(repo, None, claims, "# Log\n", [], "seed board")
    git_ops.run_git(["update-ref", "refs/heads/agent-board", sha], repo)
    return repo


def test_missing_token_exits_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    summary = notion_sync.sync_board_to_notion(tmp_path, token="")
    assert summary["skipped"] == 1
    out = capsys.readouterr().out
    assert "::notice::NOTION_TOKEN is not set" in out


def test_sync_creates_updates_and_marks_done_with_pagination(tmp_path: Path) -> None:
    repo = _setup_repo(tmp_path)
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_http(
        method: str,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        calls.append((method, url, payload))
        if method == "POST" and url.endswith("/query"):
            if payload and payload.get("start_cursor") == "page2":
                return {
                    "results": [
                        {
                            "id": "page-released",
                            "properties": {
                                "Claim ID": {
                                    "rich_text": [
                                        {"plain_text": "2026-12-13-1700-codex-old"}
                                    ]
                                },
                                "State": {"select": {"name": "working"}},
                            },
                        }
                    ],
                    "has_more": False,
                    "next_cursor": None,
                }
            return {
                "results": [
                    {
                        "id": "page-existing",
                        "properties": {
                            "Claim ID": {
                                "rich_text": [
                                    {"plain_text": "2026-12-13-1800-claude-test"}
                                ]
                            },
                            "State": {"select": {"name": "working"}},
                        },
                    }
                ],
                "has_more": True,
                "next_cursor": "page2",
            }
        return {"id": "created-id"}

    summary = notion_sync.sync_board_to_notion(
        repo,
        token="secret-token",
        database_id="db-123",
        http_fn=fake_http,
    )
    assert summary == {"created": 1, "updated": 1, "marked_done": 1, "skipped": 0}

    # Existing claim updated with null Link (since 'not-a-valid-url' is not http(s)).
    patch_existing = [
        c for c in calls if c[0] == "PATCH" and c[1].endswith("/pages/page-existing")
    ]
    assert len(patch_existing) == 1
    assert patch_existing[0][2]["properties"]["Link"] == {"url": None}

    # Unclaimed branch created.
    post_create = [c for c in calls if c[0] == "POST" and c[1].endswith("/pages")]
    assert len(post_create) == 1
    assert (
        post_create[0][2]["properties"]["Claim ID"]["rich_text"][0]["text"]["content"]
        == "unclaimed:feat/unclaimed"
    )

    # Released claim marked done, never deleted.
    patch_done = [
        c for c in calls if c[0] == "PATCH" and c[1].endswith("/pages/page-released")
    ]
    assert len(patch_done) == 1
    assert patch_done[0][2]["properties"]["State"] == {"select": {"name": "done"}}
    assert not any(c[0] == "DELETE" for c in calls)
