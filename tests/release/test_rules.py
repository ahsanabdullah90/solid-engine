from __future__ import annotations

import json
import tomllib

import pytest

from tools.release import rules
from tools.release.rules import ROOT, problems

FIRST = "2.0.0 (2026-01-01)\n- one\n- two\n- three\n"


def about(version: str, lines: int = 3, earlier: str = FIRST) -> str:
    return f"{version} (2026-02-01)\n" + "- a line\n" * lines + "\n" + earlier


def ask(new: str, notes: str, *, tags: tuple[str, ...] = (), migrations: tuple[str, ...] = ()):
    return problems(
        old="2.0.0",
        new=new,
        old_notes=FIRST,
        new_notes=notes,
        tags=list(tags),
        new_migrations=list(migrations),
    )


def test_nothing_is_asked_of_an_ordinary_change() -> None:
    assert ask("2.0.0", FIRST, migrations=("0099.py",)) == []


def test_a_release() -> None:
    assert ask("2.0.1", about("2.0.1"), tags=("v2.0.0", "db-files-1")) == []
    assert ask("2.1.0", about("2.1.0"), migrations=("0099.py",)) == []


@pytest.mark.parametrize(
    ("new", "notes", "said"),
    [
        ("2.0.1", FIRST, "must start with"),
        ("2.0.1", about("2.0.1", lines=2), "3 to 6"),
        ("2.0.1", about("2.0.1", lines=7), "3 to 6"),
        ("2.0.1", about("2.0.1", earlier=""), "earlier releases"),
        ("1.9.9", about("1.9.9", earlier=""), "not higher"),
        ("2.1.0-rc1", about("2.0.1"), "not three numbers"),
    ],
)
def test_what_a_release_may_not_be(new: str, notes: str, said: str) -> None:
    assert said in " ".join(ask(new, notes))


def test_it_must_be_higher_than_the_last_release() -> None:
    assert "not higher" in " ".join(ask("2.0.1", about("2.0.1"), tags=("v2.0.1",)))


def test_a_database_change_raises_the_second_number() -> None:
    said = ask("2.0.1", about("2.0.1"), tags=("v2.0.0",), migrations=("0099.py",))
    assert "second number" in " ".join(said)


def test_this_repository_passes() -> None:
    project = tomllib.loads((ROOT / rules.PYPROJECT).read_text(encoding="utf-8"))
    version = project["project"]["version"]
    notes = rules.releases((ROOT / rules.NOTES).read_text(encoding="utf-8"))
    assert notes[0].version == version
    assert all(len(entry.lines) in rules.LINES for entry in notes)
    screens = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    locked = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    assert screens["version"] == locked["version"] == locked["packages"][""]["version"] == version
    pinned = tomllib.loads((ROOT / "backend" / "uv.lock").read_text(encoding="utf-8"))
    ours = [p["version"] for p in pinned["package"] if p["name"] == project["project"]["name"]]
    assert ours == [version]


def test_it_reads_this_repository() -> None:
    assert rules.check("HEAD") == []
