"""The screens know every live event the backend sends (frontend/src/api/liveEvents.ts)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SCREEN_MAP = BACKEND.parent / "frontend" / "src" / "api" / "liveEvents.ts"


def _sent() -> set[str]:
    names: set[str] = set()
    for path in (BACKEND / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if called != "publish_event":
                continue
            first = node.args[0] if node.args else None
            assert isinstance(first, ast.Constant), (
                f"{path.name}:{node.lineno}: write the event's name as plain text"
            )
            names.add(first.value)
    return names


def test_every_event_is_in_the_screens_map() -> None:
    text = SCREEN_MAP.read_text(encoding="utf-8")
    block = re.search(r"EVENT_GROUPS[^=]*= \{(.*?)\n\};", text, re.DOTALL)
    assert block, "EVENT_GROUPS was not found"
    mapped = set(re.findall(r"^\s+([A-Z_]+):", block[1], re.MULTILINE))
    sent = _sent()
    assert sent, "no events were found in the backend"
    assert sent - mapped == set(), "add these to EVENT_GROUPS"
