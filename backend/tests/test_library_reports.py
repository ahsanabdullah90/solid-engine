"""The libraries that load models send no usage reports."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.embeddings import quiet_onnxruntime

BACKEND = Path(__file__).resolve().parents[1]


def test_reading_the_settings_switches_the_reports_off_whatever_the_pc_said() -> None:
    env = {**os.environ, "ORT_DISABLE_TELEMETRY": "0", "HF_HUB_DISABLE_TELEMETRY": "0"}
    code = (
        "import os, app.config;"
        "print(os.environ['ORT_DISABLE_TELEMETRY'], os.environ['HF_HUB_DISABLE_TELEMETRY'])"
    )

    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    assert out.stdout.split() == ["1", "1"]


def test_the_library_is_told_too(monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[bool] = []
    library = SimpleNamespace(disable_telemetry_events=lambda: told.append(True))
    monkeypatch.setitem(sys.modules, "onnxruntime", library)

    quiet_onnxruntime()

    assert told == [True]


def test_a_library_that_refuses_or_is_missing_stops_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse() -> None:
        raise RuntimeError("no")

    monkeypatch.setitem(
        sys.modules, "onnxruntime", SimpleNamespace(disable_telemetry_events=refuse)
    )
    quiet_onnxruntime()
    monkeypatch.setitem(sys.modules, "onnxruntime", None)  # makes the import fail
    quiet_onnxruntime()
