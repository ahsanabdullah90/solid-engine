"""Every install uses the same versions: constraints.txt (what pip reads) matches uv.lock."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
LOCKED_EXTRAS = ("dev", "local", "search", "transcription")


def _name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9._-]+", requirement)
    assert match, requirement
    return re.sub(r"[-_.]+", "-", match.group()).lower()


def _constraints() -> list[tuple[str, str]]:
    lines = (BACKEND / "constraints.txt").read_text(encoding="utf-8").splitlines()
    pins = []
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        requirement = line.split(";")[0].strip()
        assert "==" in requirement, f"not pinned: {line}"
        name, version = requirement.split("==")
        pins.append((_name(name), version))
    return pins


def test_every_pinned_version_is_the_locked_one() -> None:
    lock = tomllib.loads((BACKEND / "uv.lock").read_text(encoding="utf-8"))
    locked = {(_name(p["name"]), p["version"]) for p in lock["package"] if "version" in p}
    assert [pin for pin in _constraints() if pin not in locked] == []


def test_every_dependency_in_pyproject_is_pinned() -> None:
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = list(project["dependencies"])
    for extra in LOCKED_EXTRAS:
        wanted += project["optional-dependencies"][extra]
    pinned = {name for name, _ in _constraints()}
    assert sorted({_name(r) for r in wanted} - pinned) == []
