"""What a pull request that raises the version must hold.

    python -m tools.release.rules --base origin/main

It asks nothing of a pull request that leaves the version and the release notes alone.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.version import numbers, releases  # noqa: E402

PYPROJECT = "backend/pyproject.toml"
NOTES = "backend/app/release_notes.txt"
MIGRATIONS = "backend/alembic/versions"
LINES = range(3, 7)


def problems(
    *,
    old: str,
    new: str,
    old_notes: str,
    new_notes: str,
    tags: list[str],
    new_migrations: list[str],
) -> list[str]:
    """``old`` and ``new`` are the version before and after; ``tags`` the releases made."""
    if old == new and old_notes == new_notes:
        return []
    try:
        entries = releases(new_notes)
        earlier = releases(old_notes)
        after = numbers(new)
        released = [numbers(tag[1:]) for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
        last = max(released, default=numbers(old))
    except ValueError as exc:
        return [str(exc)]
    found: list[str] = []
    if not entries or entries[0].version != new:
        found.append(f"{NOTES} must start with what version {new} is about.")
    elif len(entries[0].lines) not in LINES:
        found.append(f"{NOTES}: version {new} needs {LINES[0]} to {LINES[-1]} lines.")
    if old != new:
        if after <= max(last, numbers(old)):
            found.append(f"Version {new} is not higher than what came before it.")
        if new_migrations and after[:2] == last[:2]:
            found.append("The database changes, so the second number must be raised.")
        if entries[1:] != earlier:
            found.append(f"{NOTES}: keep what the earlier releases were about, below the new one.")
    return found


def _git(*args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, encoding="utf-8"
    )
    return done.stdout


def _at(revision: str, path: str) -> str:
    """A file as it was, or nothing when it did not exist."""
    if not _git("ls-tree", revision, "--", path).strip():
        return ""
    return _git("show", f"{revision}:{path}")


def _version(revision: str) -> str:
    return str(tomllib.loads(_at(revision, PYPROJECT))["project"]["version"])


def check(base: str, head: str = "HEAD") -> list[str]:
    start = _git("merge-base", base, head).strip()
    tags = _git("tag", "--list", "v*").split()
    released = [tag for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
    since = max(released, key=lambda tag: numbers(tag[1:]), default=start)
    added = _git("diff", "--name-only", "--diff-filter=A", since, head, "--", MIGRATIONS).split()
    return problems(
        old=_version(start),
        new=_version(head),
        old_notes=_at(start, NOTES),
        new_notes=_at(head, NOTES),
        tags=tags,
        new_migrations=added,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.release.rules", description=__doc__)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args(argv)
    found = check(args.base, args.head)
    for problem in found:
        print(problem)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
