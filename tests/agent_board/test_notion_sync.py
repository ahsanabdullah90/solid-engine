"""Mocked HTTP tests for the Notion mirror of the plan."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tools.agent_board import git_ops, notion_sync, plan

REPO_ROOT = Path(__file__).resolve().parents[2]


def _status(**changes: str) -> str:
    lines = ["# Status", "", plan.SECTION, "", "| Phase | Done | In progress | Updated |"]
    lines.append("| --- | --- | --- | --- |")
    for phase in plan.PHASES:
        cells = changes.get(f"p{phase}", "| | | 2026-12-29 |")
        lines.append(f"| {phase} {cells}")
    return "\n".join([*lines, "", "## Next", ""])


def _page(page_id: str, key: str, state: str, title: str = "", date: str | None = None) -> dict:
    return {
        "id": page_id,
        "properties": {
            "Claim ID": {"rich_text": [{"plain_text": key}]},
            "State": {"select": {"name": state}},
            "Task": {"title": [{"plain_text": title}]},
            "Started": {"date": {"start": date} if date else None},
        },
    }


class FakeNotion:
    def __init__(self, pages: list[dict]) -> None:
        self.pages = pages
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(
        self, method: str, url: str, headers: dict[str, str], payload: dict[str, Any] | None
    ) -> dict[str, Any]:
        if url.endswith("/query"):
            return {"results": self.pages, "has_more": False}
        assert payload is not None
        self.writes.append((method, url.rsplit("/", 1)[-1], payload["properties"]))
        return {}


def test_the_repository_table_reads() -> None:
    rows = plan.parse_plan((REPO_ROOT / "STATUS.md").read_text(encoding="utf-8"))

    steps = sum(len(steps) for _, steps in plan.PHASES.values())
    assert len(rows) == len(plan.PHASES) + steps
    assert len({row.key for row in rows}) == len(rows)


def test_states_of_steps_and_phases() -> None:
    every_step_of_2 = " ".join(plan.PHASES[2][1])
    rows = {
        row.key: row
        for row in plan.parse_plan(
            _status(p1="| 1F | 1B | 2026-12-28 |", p2=f"| {every_step_of_2} | | 2026-12-27 |")
        )
    }

    assert (rows["plan:1F"].state, rows["plan:1F"].date) == ("done", "2026-12-28")
    assert rows["plan:1B"].state == "in progress"
    assert (rows["plan:1C"].state, rows["plan:1C"].date) == ("not started", None)
    assert rows["plan:phase-1"].state == "in progress"
    assert rows["plan:phase-2"].state == "done"
    assert rows["plan:phase-9"].state == "not started"


@pytest.mark.parametrize(
    "text",
    [
        "# Status\n",
        _status(p1="| 9A | | 2026-12-29 |"),
        _status(p1="| 1A | 1A | 2026-12-29 |"),
        _status(p1="| | | soon |"),
        _status().replace("| 10 | | | 2026-12-29 |\n", ""),
    ],
)
def test_a_wrong_table_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        plan.parse_plan(text)


def test_only_what_differs_is_written_and_old_claim_rows_are_closed(tmp_path: Path) -> None:
    (tmp_path / "STATUS.md").write_text(_status(p1="| 1F | | 2026-12-29 |"), encoding="utf-8")
    fake = FakeNotion(
        [
            _page("same", "plan:1F", "done", "1F Setup safety", "2026-12-29"),
            _page("old-state", "plan:1A", "done", "1A Update both PCs"),
            _page("claim", "2026-12-13-1800-claude-test", "working"),
            _page("closed", "2026-12-12-0900-claude-old", "done"),
            _page("by-hand", "", "working"),
        ]
    )

    summary = notion_sync.sync_plan_to_notion(tmp_path, token="t", http_fn=fake)

    rows = plan.parse_plan(_status())
    assert summary == {"created": len(rows) - 2, "updated": 1, "marked_done": 1, "skipped": 0}
    patched = {target: props for method, target, props in fake.writes if method == "PATCH"}
    assert set(patched) == {"old-state", "claim"}
    assert patched["old-state"]["State"] == {"select": {"name": "not started"}}
    assert patched["claim"] == {"State": {"select": {"name": "done"}}}


def test_a_push_that_leaves_the_table_alone_sends_nothing(tmp_path: Path) -> None:
    git_ops.run_git(["init", "--initial-branch=main"], tmp_path)
    git_ops.run_git(["config", "user.name", "Tester"], tmp_path)
    git_ops.run_git(["config", "user.email", "tester@example.com"], tmp_path)
    (tmp_path / "STATUS.md").write_text(_status(), encoding="utf-8")
    git_ops.run_git(["add", "STATUS.md"], tmp_path)
    git_ops.run_git(["commit", "-m", "table"], tmp_path)
    (tmp_path / "STATUS.md").write_text(_status() + "Other words.\n", encoding="utf-8")
    fake = FakeNotion([])

    summary = notion_sync.sync_plan_to_notion(tmp_path, token="t", previous="HEAD", http_fn=fake)

    assert summary["skipped"] == 1
    assert fake.writes == []


def test_missing_token_exits_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    assert notion_sync.sync_plan_to_notion(tmp_path, token="")["skipped"] == 1
    assert "::notice::NOTION_TOKEN is not set" in capsys.readouterr().out
