"""Build a release from its tag, twice, and compare the two builds.

    python .github/scripts/release_windows.py <new or empty output folder>
    python .github/scripts/release_windows.py --compare <built folder> <new or empty folder>

The first form runs on the tag of a release: it refuses any other commit, builds the installer's
folder twice, fails when a file differs, packs the first one, then starts that build and installs
that ``Setup.exe`` (so it needs a throwaway machine, as those tests do). Beside the result it
writes the list of every file with its SHA-256, and the fingerprints of ``Setup.exe``, the first
file a person gets, and of the package, which the update card asks for. The second form builds once more and compares with a folder already built: it is the trial
of the comparison, and needs no tag. Windows only. Nothing is signed, uploaded or published.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOTES = ROOT / "backend" / "app" / "release_notes.txt"
# Files that may differ between two builds of one commit. Each needs its reason written here.
MAY_DIFFER: frozenset[str] = frozenset()


class ReleaseError(RuntimeError):
    """The release is not built; the text says why."""


def git(*args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, encoding="utf-8"
    )
    return done.stdout.strip()


def project_version() -> str:
    project = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    return str(project["project"]["version"])


def tag_refusal(*, tags: list[str], version: str, on_main: bool, changed: str) -> str | None:
    """Why this checkout is not the release of ``version``, or None."""
    if f"v{version}" not in tags:
        return f"This commit does not carry the tag v{version}."
    if not on_main:
        return "The tagged commit is not on main."
    if changed:
        return f"Files were changed after the checkout: {changed.splitlines()[0]}"
    return None


def check_release() -> str:
    sys.path.insert(0, str(ROOT / "backend"))
    from app.version import releases

    version = project_version()
    on_main = subprocess.run(
        ["git", "merge-base", "--is-ancestor", "HEAD", "origin/main"], cwd=ROOT, check=False
    )
    refusal = tag_refusal(
        tags=git("tag", "--points-at", "HEAD").split(),
        version=version,
        on_main=on_main.returncode == 0,
        changed=git("status", "--porcelain", "--untracked-files=no"),
    )
    if refusal:
        raise ReleaseError(refusal)
    said = releases(NOTES.read_text(encoding="utf-8"))
    if not said or said[0].version != version:
        raise ReleaseError(f"{NOTES.name} does not start with version {version}.")
    return version


def file_list(folder: Path) -> dict[str, str]:
    found = {}
    for path in folder.rglob("*"):
        if path.is_file():
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            found[path.relative_to(folder).as_posix()] = digest
    return found


def differences(first: dict[str, str], second: dict[str, str]) -> list[str]:
    """One line for every file that is not the same in both builds."""
    lines = []
    for name in sorted((first.keys() | second.keys()) - MAY_DIFFER):
        if name not in second:
            lines.append(f"only in the first build: {name}")
        elif name not in first:
            lines.append(f"only in the second build: {name}")
        elif first[name] != second[name]:
            lines.append(f"differs: {name}")
    return lines


def build_again(built: Path, second: Path) -> dict[str, str]:
    """Build into ``second`` and fail when it is not what ``built`` holds."""
    import build_windows

    build_windows.build(second)
    first = file_list(built)
    found = differences(first, file_list(second))
    if found:
        shown = "\n".join(found[:200])
        raise ReleaseError(f"{len(found)} files are not the same in two builds:\n{shown}")
    print(f"Two builds hold the same {len(first)} files.")
    return first


def fingerprint(path: Path) -> str:
    """Written beside the file and returned: what the person compares after downloading."""
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    path.with_name(f"{path.name}.sha256").write_text(digest, encoding="ascii")
    return digest


def try_what_was_packed(built: Path, setup: Path) -> None:
    """Start the built app, then install that very ``Setup.exe``, as a pull request's run does."""
    for script, target in (("smoke_windows.py", built), ("install_windows.py", setup)):
        done = subprocess.run(
            [sys.executable, str(Path(__file__).with_name(script)), str(target)], check=False
        )
        if done.returncode != 0:
            raise ReleaseError(f"{script} failed: this is not a release.")


def release(out: Path) -> None:
    import build_windows
    import pack_windows

    version = check_release()
    if out.exists() and any(out.iterdir()):
        raise ReleaseError(f"{out} is not empty. Give a new or empty folder.")
    first = out / "first"
    build_windows.build(first)
    files = build_again(first, out / "second")
    setup = pack_windows.pack(first, out / "releases")
    try_what_was_packed(first, setup)
    listed = "".join(f"{digest}  {name}\n" for name, digest in sorted(files.items()))
    (out / "files.sha256").write_text(listed, encoding="utf-8")
    package = next((out / "releases").glob("*-full.nupkg"))
    print(f"Version {version} from {git('rev-parse', 'HEAD')}.")
    for made in (setup, package):
        print(f"Fingerprint of {made.name}: {fingerprint(made)}")
    print(f"Runner image: {os.environ.get('ImageVersion', 'not on a runner')}")
    print("Nothing was signed, uploaded or published.")


def main(argv: list[str]) -> int:
    if sys.platform != "win32" or len(argv) not in (1, 3):
        print(__doc__)
        return 2
    import build_windows

    try:
        if len(argv) == 1:
            release(Path(argv[0]).resolve())
        elif argv[0] == "--compare":
            build_again(Path(argv[1]).resolve(), Path(argv[2]).resolve())
        else:
            print(__doc__)
            return 2
    except (ReleaseError, build_windows.BuildError) as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
