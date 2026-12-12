from __future__ import annotations

from pathlib import Path

import pytest

from app.services import incidents


@pytest.fixture(autouse=True)
def _isolate_crash_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pytest incident writes out of the live .solid_cache/logs/crash_report.jsonl."""
    monkeypatch.setattr(incidents, "DEFAULT_CRASH_LOG_PATH", tmp_path / "crash_report.jsonl")
