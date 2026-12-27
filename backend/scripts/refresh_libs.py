"""Install the libraries again after an update, and only then. Both launchers call this.

Usage (from backend/, with the app's own Python):  python scripts/refresh_libs.py

After a successful install a fingerprint of the files that decide it is saved inside
``backend/.venv`` and ``frontend/node_modules``. A start where nothing changed installs nothing and
needs no internet. A failed install saves nothing, so the next start tries again. Add-ons stay:
nothing is uninstalled, and the GPU build of PyTorch is never replaced.

Standard library only: it must run before the libraries are in order.
"""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
STAMP = "solid-libs.sha256"


class UpdateFailed(RuntimeError):
    """A plain-language reason the libraries could not be updated."""


def fingerprint(files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def _is_current(stamp: Path, wanted: str) -> bool:
    try:
        return stamp.read_text(encoding="utf-8").strip() == wanted
    except OSError:
        return False


def extras(has_module: Callable[[str], bool]) -> str:
    """The extras to install: the usual two, plus the add-ons this PC already has."""
    names = ["dev", "local"]
    # The GPU add-on picks its own versions; adding pinned add-ons beside it could undo them.
    if not has_module("sentence_transformers"):
        if has_module("onnxruntime") and has_module("tokenizers"):
            names.append("search")
        if has_module("faster_whisper"):
            names.append("transcription")
    return ",".join(names)


def _update(
    stamp: Path,
    wanted: str,
    command: list[str],
    folder: Path,
    run: Callable[[list[str], Path], int],
    what: str,
) -> None:
    print(f"Updating the {what} libraries (first start, or the app was updated)...", flush=True)
    stamp.unlink(missing_ok=True)  # our own file: a half-finished install must be tried again
    if run(command, folder) != 0:
        raise UpdateFailed(
            f"The {what} libraries could not be updated (see the messages above). Check the "
            "internet connection and start again."
        )
    stamp.parent.mkdir(exist_ok=True)
    stamp.write_text(wanted, encoding="utf-8")


def refresh(
    *,
    backend: Path,
    frontend: Path,
    venv: Path,
    run: Callable[[list[str], Path], int],
    npm: str | None,
    has_module: Callable[[str], bool],
) -> None:
    constraints = backend / "constraints.txt"
    stamp = venv / STAMP
    wanted = fingerprint([constraints, backend / "pyproject.toml"])
    if not _is_current(stamp, wanted):
        command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
        command += ["-c", str(constraints), "-e", f".[{extras(has_module)}]"]
        _update(stamp, wanted, command, backend, run, "Python")

    modules = frontend / "node_modules"
    stamp = modules / STAMP
    wanted = fingerprint([frontend / "package-lock.json"])
    if not _is_current(stamp, wanted):
        if npm is None:
            raise UpdateFailed("Node.js was not found. Install Node.js 22 LTS, then start again.")
        _update(stamp, wanted, [npm, "ci"], frontend, run, "screen")


def _run(command: list[str], folder: Path) -> int:
    try:
        return subprocess.run(command, cwd=folder, check=False).returncode
    except OSError:
        return 1


def main() -> int:
    try:
        refresh(
            backend=BACKEND_DIR,
            frontend=BACKEND_DIR.parent / "frontend",
            venv=Path(sys.prefix),
            run=_run,
            npm=shutil.which("npm"),
            has_module=lambda name: importlib.util.find_spec(name) is not None,
        )
    except UpdateFailed as exc:
        print(f"ERROR: {exc}")
        if sys.version_info >= (3, 13):
            print(
                "backend/.venv uses a Python newer than 3.12, which the database package does not "
                "support. Install Python 3.12, delete backend/.venv and start again."
            )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
