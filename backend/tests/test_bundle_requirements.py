"""The libraries the installer will carry."""

from __future__ import annotations

import re
from pathlib import Path

BUNDLE = Path(__file__).resolve().parents[1] / "requirements-bundle.txt"


def requirements() -> dict[str, str]:
    """Name -> everything said about it, its hashes included."""
    text = BUNDLE.read_text(encoding="utf-8").replace("\\\n", " ")
    lines = [line for line in text.splitlines() if line and not line.lstrip().startswith("#")]
    return {re.split(r"[=<>\[ ;]", line, maxsplit=1)[0].lower(): line for line in lines}


def test_every_library_is_named_by_version_and_hash() -> None:
    found = requirements()

    assert "fastapi" in found and "cryptography" in found
    for name, line in found.items():
        assert "==" in line and "--hash=sha256:" in line, name


def test_no_add_on_is_in_the_list() -> None:
    """``av`` carries GPL libraries; it is only ever downloaded by an Install button."""
    for name in ("av", "faster-whisper", "ctranslate2", "torch", "docling", "onnxruntime"):
        assert name not in requirements()
