"""Add-ons install at the locked versions; the GPU packages come from PyTorch's own index."""

from __future__ import annotations

import subprocess
from typing import Any

from app.modules.system_check import addons


def test_addons_install_with_the_constraints_file(monkeypatch: Any) -> None:
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    addons._pip_install(["av"], addon="transcription")
    addons._pip_install(["torch"], locked=False, addon="gpu")

    assert commands[0][commands[0].index("-c") + 1].endswith("constraints.txt")
    assert "-c" not in commands[1]
