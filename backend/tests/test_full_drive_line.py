from __future__ import annotations

from pathlib import Path

import pytest

from app.api import routes_workload
from app.supervisor import run


def test_the_api_passes_on_what_the_supervisor_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run, "FULL_DRIVE_FILE", tmp_path / "status" / "full_drive.json")
    monkeypatch.setattr(routes_workload, "STATUS_DIR", tmp_path / "status")
    assert routes_workload._full_drive() is None

    run.note_full_drive("D:")
    assert routes_workload._full_drive() == "D:"

    run.note_full_drive(None)
    assert routes_workload._full_drive() is None
