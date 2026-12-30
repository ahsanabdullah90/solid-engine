"""The app's version, and what each release is about (``release_notes.txt``).

The version is written in one place, ``backend/pyproject.toml``. The installed app has no such
file: the build writes the version, with the commit, into ``installed.json``. Standard library
only: the release rule (``tools/release``) reads the notes with the same code.
"""

from __future__ import annotations

import json
import re
import tomllib
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app.paths import PROGRAM_DIR

NOTES = PROGRAM_DIR / "backend" / "app" / "release_notes.txt"
# Where Velopack puts the program folder inside its package.
IN_PACKAGE = "lib/app/"
NOTES_NAME = "backend/app/release_notes.txt"
MIGRATIONS = "backend/alembic/versions/"
_HEADING = re.compile(r"(\d+\.\d+\.\d+) \((\d{4}-\d{2}-\d{2})\)")


def numbers(version: str) -> tuple[int, int, int]:
    """The three numbers versions are ordered by. Nothing may follow them, such as ``-rc1``."""
    found = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    if not found:
        raise ValueError(f"The version {version!r} is not three numbers.")
    return int(found[1]), int(found[2]), int(found[3])


def running_version(program: Path = PROGRAM_DIR) -> str:
    note = program / "installed.json"
    if note.is_file():
        return str(json.loads(note.read_text(encoding="utf-8-sig"))["version"]).split("+")[0]
    project = tomllib.loads((program / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    return str(project["project"]["version"])


@dataclass(frozen=True)
class Release:
    version: str
    date: str
    lines: tuple[str, ...]


def releases(text: str) -> list[Release]:
    """Every release in the notes, newest first, as the file has them."""
    found: list[tuple[str, str, list[str]]] = []
    for line in filter(None, (raw.strip() for raw in text.splitlines())):
        if heading := _HEADING.fullmatch(line):
            found.append((heading[1], heading[2], []))
        elif found and line.startswith("- "):
            found[-1][2].append(line[2:])
        else:
            raise ValueError(f"Neither a release's heading nor one of its lines: {line!r}")
    order = [numbers(version) for version, _, _ in found]
    if order != sorted(set(order), reverse=True):
        raise ValueError("The releases are not newest first, each once.")
    return [Release(version, date, tuple(lines)) for version, date, lines in found]


def newest_migration(names: Iterable[str]) -> str:
    """The last database step among these file names, or nothing when there is none."""
    steps = [name for name in names if re.fullmatch(r"\d{4}_\w+\.py", name)]
    return max(steps, default="").removesuffix(".py")


@dataclass(frozen=True)
class PackageAbout:
    releases: tuple[Release, ...]  # those newer than the installed version, newest first
    database_changes: bool


def about_package(package: Path, installed: str, program: Path = PROGRAM_DIR) -> PackageAbout:
    """What an update package is about, read before anything is stopped. Nothing is unpacked."""
    try:
        with zipfile.ZipFile(package) as packed:
            names = packed.namelist()
            text = packed.read(IN_PACKAGE + NOTES_NAME).decode("utf-8-sig")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError(f"{package.name} does not say what it is about.") from exc
    newer = tuple(r for r in releases(text) if numbers(r.version) > numbers(installed))
    folder = IN_PACKAGE + MIGRATIONS
    theirs = newest_migration(n.removeprefix(folder) for n in names if n.startswith(folder))
    ours = newest_migration(path.name for path in (program / MIGRATIONS).glob("*.py"))
    return PackageAbout(newer, theirs > ours)
