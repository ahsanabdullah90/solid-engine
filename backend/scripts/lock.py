"""Lock the Python dependencies, so every PC and CI run installs the same versions.

`uv.lock` is the lockfile. `constraints.txt` is written from it, and is what `pip` installs with
(`-c constraints.txt`), so a PC needs no new tool. `requirements-bundle.txt` is also written from
it: the libraries the installer will carry, each with its hashes, and no add-on (so no `av`).

    python scripts/lock.py             after changing dependencies in pyproject.toml
    python scripts/lock.py --upgrade   move everything to the newest allowed versions
    python scripts/lock.py --check     fail if a file is out of date (run by CI)

Needs uv (`pip install uv`).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
CONSTRAINTS = BACKEND_DIR / "constraints.txt"
# Not "gpu": PyTorch comes from its own download index, chosen on the PC that has the card.
EXTRAS = ("dev", "local", "search", "transcription")
BUNDLE = BACKEND_DIR / "requirements-bundle.txt"
HEADER = "# Written from uv.lock by scripts/lock.py. Do not edit by hand.\n"


def _uv(*args: str) -> str:
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "uv", *args],
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:  # pragma: no cover - no Python executable to start
        raise SystemExit(f"Could not start uv: {exc}") from exc
    if proc.returncode != 0:
        raise SystemExit(proc.stderr.strip() or f"uv {args[0]} failed")
    return proc.stdout


def exported_constraints() -> str:
    extras = [part for extra in EXTRAS for part in ("--extra", extra)]
    text = _uv(
        "export",
        "--frozen",
        "--no-hashes",
        "--no-emit-project",
        "--no-header",
        "--no-annotate",
        *extras,
    )
    return HEADER + text


def exported_bundle() -> str:
    """What the installed app starts with: no extra, every file named by its hash."""
    return HEADER + _uv("export", "--frozen", "--no-emit-project", "--no-header", "--no-annotate")


def main(argv: list[str]) -> int:
    if "--check" in argv:
        _uv("lock", "--check")
        for path, text in ((CONSTRAINTS, exported_constraints()), (BUNDLE, exported_bundle())):
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                print(f"{path.name} does not match uv.lock. Run: python scripts/lock.py")
                return 1
        print("uv.lock, constraints.txt and requirements-bundle.txt are up to date.")
        return 0
    _uv("lock", *(["--upgrade"] if "--upgrade" in argv else []))
    CONSTRAINTS.write_text(exported_constraints(), encoding="utf-8", newline="\n")
    BUNDLE.write_text(exported_bundle(), encoding="utf-8", newline="\n")
    print("Wrote uv.lock, constraints.txt and requirements-bundle.txt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
