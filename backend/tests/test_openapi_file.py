"""The saved API description is the one the app produces."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "openapi_script", Path(__file__).resolve().parents[1] / "scripts" / "openapi.py"
)
openapi_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(openapi_script)


def test_the_saved_description_is_current() -> None:
    assert openapi_script.SAVED.read_text(encoding="utf-8") == openapi_script.current(), (
        "openapi.json does not match the app. Run: python scripts/openapi.py"
    )
