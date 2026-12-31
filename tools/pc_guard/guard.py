"""A picture of the computer before a piece of work, and a comparison after it.

Read only: the one thing it writes is its own report. Standard library only, and run by its
path, so that it works with `python -I`:

    python -I tools/pc_guard/guard.py before --out <file> [--also <folder> ...]
    python -I tools/pc_guard/guard.py after --against <file> [--expect <path or pattern> ...]
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CODE_SUFFIXES = (".py", ".pyi", ".ipynb")
_JUNCTION = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT: a folder that leads elsewhere
WINDOWS = os.name == "nt"


def plain(path: str | os.PathLike[str]) -> str:
    return str(path).replace("\\", "/")


def fingerprint(path: Path) -> list[Any]:
    """[size, time of last change, SHA-256], or why it could not be read."""
    try:
        stat = path.stat()
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as exc:
        return ["unreadable", type(exc).__name__]
    return [stat.st_size, stat.st_mtime_ns, digest]


def _is_junction(entry: os.DirEntry[str]) -> bool:
    try:
        return getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0) == _JUNCTION
    except OSError:
        return True  # what cannot be looked at is not walked into


def walk(folder: Path, skip: tuple[str, ...] = ()) -> Any:
    """Every file under a folder, by listing only: links and junctions are not followed."""
    waiting = [str(folder)]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        inside = os.path.normcase(entry.path)
                        if entry.name != "__pycache__" and inside not in skip:
                            if not _is_junction(entry):
                                waiting.append(entry.path)
                    else:
                        yield entry
        except OSError:
            continue


def venv_python(clone: Path) -> Path | None:
    for venv in (clone / "backend" / ".venv", clone / ".venv"):
        for python in (venv / "Scripts" / "python.exe", venv / "bin" / "python"):
            if python.is_file():
                return python
    return None


def base_of(python: Path) -> tuple[Path, list[Path]]:
    """The interpreter a venv stands on, and the folders that hold its libraries."""
    asked = subprocess.run(
        [
            str(python),
            "-I",
            "-B",
            "-c",
            "import sys;print(sys.base_prefix);print(sys.version_info[1])",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.split("\n")
    base = Path(asked[0].strip())
    if (base / "python.exe").is_file():
        return base / "python.exe", [base / "Lib", base / "Scripts"]
    name = f"python3.{asked[1].strip()}"
    return base / "bin" / name, [base / "lib" / name]


def python_files(clone: Path) -> dict[str, list[Any]]:
    python = venv_python(clone)
    if python is None:
        raise SystemExit("No venv Python found in the clone.")
    venv = python.parent.parent
    base, base_folders = base_of(python)
    found = {plain(python): fingerprint(python), plain(base): fingerprint(base)}
    own = [venv / "Lib", venv / "Scripts"] if WINDOWS else [venv / "lib", venv / "bin"]
    for folder in [*own, *base_folders]:
        for entry in walk(folder):
            found[plain(entry.path)] = fingerprint(Path(entry.path))
    return found


def git_state(clone: Path) -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(clone), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=120,
        ).stdout

    changed = {}
    for record in git("status", "--porcelain", "-z", "--untracked-files=all").split("\0"):
        if len(record) > 3:
            path = record[3:]
            changed[path] = [record[:2], *fingerprint(clone / path)]
    return {"head": git("rev-parse", "HEAD").strip(), "changed": changed}


def profile(home: Path, skip: tuple[str, ...]) -> dict[str, list[int]]:
    """For each top folder of the user's folder: how many code files, and the newest change.

    Names and times only: no file is opened, so nothing that is only online is fetched.
    """
    found: dict[str, list[int]] = {}
    try:
        with os.scandir(home) as entries:
            tops = list(entries)
    except OSError as exc:
        raise SystemExit(f"The user's folder cannot be listed: {type(exc).__name__}") from exc

    def note(key: str, entry: os.DirEntry[str]) -> None:
        if not entry.name.lower().endswith(CODE_SUFFIXES):
            return
        try:
            changed = entry.stat(follow_symlinks=False).st_mtime_ns
        except OSError:
            changed = 0
        count, newest = found.get(key, [0, 0])
        found[key] = [count + 1, max(newest, changed)]

    for top in tops:
        if not top.is_dir(follow_symlinks=False):
            note(".", top)
        elif not _is_junction(top) and os.path.normcase(top.path) not in skip:
            for entry in walk(Path(top.path), skip):
                note(top.name, entry)
    return found


def picture(
    clone: Path, home: Path, leave_out: tuple[Path, ...] = (), also: tuple[Path, ...] = ()
) -> dict[str, Any]:
    skip = tuple(os.path.normcase(str(path)) for path in (clone, *leave_out))
    return {
        "taken": datetime.now(UTC).isoformat(),
        "clone": plain(clone),
        "git": git_state(clone),
        "python": python_files(clone),
        "profile": profile(home, skip),
        "also_folders": [plain(folder) for folder in also],
        "also": {
            f"{plain(folder).rstrip('/')}/{top}": counted
            for folder in also
            for top, counted in profile(folder, skip).items()
        },
    }


def differences(before: dict[str, Any], after: dict[str, Any]) -> list[tuple[str, str]]:
    """(place, what differs) for everything that is not as it was."""
    found: list[tuple[str, str]] = []
    if before["git"]["head"] != after["git"]["head"]:
        found.append(("git", "HEAD"))
    for place, old, new in (
        ("git", before["git"]["changed"], after["git"]["changed"]),
        ("python", before["python"], after["python"]),
        ("profile", before["profile"], after["profile"]),
        ("also", before["also"], after["also"]),
    ):
        found += [
            (place, key) for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)
        ]
    return found


def numbers(counted: list[int] | None) -> str:
    """A folder of the picture in words: how many code files, and the newest change."""
    if not counted:
        return "no code files"
    count, newest = counted
    when = (
        datetime.fromtimestamp(newest / 1e9, UTC).isoformat(timespec="seconds")
        if newest
        else "unknown"
    )
    return f"code files: {count}, newest {when}"


def save_beside(before: Path, found: dict[str, Any]) -> Path:
    """Keep the picture from after next to the one from before; nothing is written over."""
    number = 1
    while True:
        more = "" if number == 1 else f"-{number}"
        target = before.with_name(f"{before.stem}.after{more}.json")
        try:
            with target.open("x", encoding="utf-8") as handle:
                json.dump(found, handle)
            return target
        except FileExistsError:
            number += 1


def expected(name: str, patterns: list[str]) -> bool:
    return any(name == plain(p) or fnmatch.fnmatchcase(name, plain(p)) for p in patterns)


def main(argv: list[str] | None = None, *, home: Path | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pc_guard")
    parser.add_argument("what", choices=["before", "after"])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--against", type=Path)
    parser.add_argument("--expect", nargs="*", default=[])
    parser.add_argument("--also", type=Path, action="append", default=[])
    parser.add_argument("--clone", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    clone = args.clone.resolve()
    home = (home or Path.home()).resolve()

    if args.what == "before":
        if args.out is None or args.out.exists():
            parser.error("before needs --out, a file that is not there yet")
        also = tuple(folder.resolve() for folder in args.also)
        found = picture(clone, home, (args.out.resolve().parent,), also)
        with args.out.open("x", encoding="utf-8") as handle:
            json.dump(found, handle)
        print(f"Recorded {len(found['python'])} Python files and {len(found['profile'])} folders.")
        return 0

    if args.against is None:
        parser.error("after needs --against")
    before = json.loads(args.against.read_text(encoding="utf-8"))
    if before["clone"] != plain(clone):
        print("That picture is of another clone.")
        return 1
    also = tuple(Path(folder) for folder in before["also_folders"])  # the same places as before
    now = picture(clone, home, (args.against.resolve().parent,), also)
    print(f"The picture from after is in {save_beside(args.against, now).name}.")
    changed = differences(before, now)
    surprises = [(place, name) for place, name in changed if not expected(name, args.expect)]
    for place in ("git", "python", "profile", "also"):
        total = sum(1 for p, _ in changed if p == place)
        new = [name for p, name in surprises if p == place]
        print(f"{place}: {total} differences, {len(new)} not announced")
        for name in new[:50]:
            print(f"  {name}")
            if place in ("profile", "also"):
                print(f"    before: {numbers(before[place].get(name))}")
                print(f"    after:  {numbers(now[place].get(name))}")
    return 1 if surprises else 0


if __name__ == "__main__":
    sys.exit(main())
