from __future__ import annotations

from pathlib import Path

import pytest

from app.config import settings
from app.module_registry import fill_links
from app.services import embeddings, incidents

# As the API and the worker do when they start: parts that may not import each other are linked.
fill_links()


@pytest.fixture(autouse=True)
def _isolate_crash_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pytest incident writes out of the live .solid_cache/logs/crash_report.jsonl."""
    monkeypatch.setattr(incidents, "DEFAULT_CRASH_LOG_PATH", tmp_path / "crash_report.jsonl")


@pytest.fixture(autouse=True)
def _no_search_model_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests do not depend on a search model this computer may have downloaded."""
    monkeypatch.setattr(embeddings, "_choose", lambda: None)
    monkeypatch.setattr(embeddings, "_active", {})


@pytest.fixture(autouse=True)
def _workload_defaults_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test folders live under the system temp folder (AppData on Windows) and must be read.

    The guard would wait for an idle PC, and the starting approval mode is manual: tests that
    check those behaviours switch them back on themselves.
    """
    monkeypatch.setattr(settings, "protect_system_folders", False)
    monkeypatch.setattr(settings, "workload_guard_enabled", False)
    monkeypatch.setattr(settings, "approval_mode", "auto")
