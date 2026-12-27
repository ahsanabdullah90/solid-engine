"""Tests for the Markdown allowlist in .github/scripts/check_pr_rules.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "check_pr_rules", REPO_ROOT / ".github" / "scripts" / "check_pr_rules.py"
)
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)


def _added(monkeypatch: pytest.MonkeyPatch, *paths: str) -> list[str]:
    monkeypatch.setattr(rules, "git", lambda *args: "\n".join(paths))
    return rules.check_allowed_markdown("origin/main..HEAD")


def test_decision_records_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _added(monkeypatch, "docs/adr/template.md", "docs/adr/0001-a-choice.md") == []


@pytest.mark.parametrize("path", ["docs/notes.md", "adr/0001-a-choice.md", "docs/adr.md"])
def test_other_new_markdown_is_still_blocked(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    errors = _added(monkeypatch, path)
    assert len(errors) == 1
    assert path in errors[0]


def test_allowlist_matches_agents_md() -> None:
    text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    rule = next(line for line in text.splitlines() if "blocks new `.md` files" in line)
    for pattern in ("docs/adr/*.md", "docs/templates/*.example.md", "tools/*/README.md"):
        assert pattern in rules.ALLOWED_MD_FILES
        assert f"`{pattern}`" in rule
