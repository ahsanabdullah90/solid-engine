"""Build a release from its tag, twice, and compare the two builds.

    python .github/scripts/release_windows.py <new or empty output folder>
    python .github/scripts/release_windows.py --compare <built folder> <new or empty folder>
    python .github/scripts/release_windows.py --draft <the output folder of the first form>

The first form runs on the tag of a release: it refuses any other commit, builds the installer's
folder twice, fails when a file differs, packs the first one, then starts that build and installs
that ``Setup.exe`` (so it needs a throwaway machine, as those tests do). Beside the result it
writes the list of every file with its SHA-256, and the fingerprints of ``Setup.exe``, the first
file a person gets, and of the package, which the update card asks for. The second form builds once more and compares with a folder already built: it is the trial
of the comparison, and needs no tag. The third form puts the result in a draft release on GitHub,
which only people who can change the repository see. Windows only. Nothing is signed or published.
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


def draft_files(out: Path) -> list[Path]:
    """The five files of a release. Anything missing or doubled means there is no release."""
    found = [out / "files.sha256"]
    for pattern in ("*-Setup.exe", "*-full.nupkg"):
        made = list((out / "releases").glob(pattern))
        if len(made) != 1:
            raise ReleaseError(f"Expected one {pattern} in {out / 'releases'}, found {len(made)}.")
        found += [made[0], made[0].with_name(f"{made[0].name}.sha256")]
    missing = [path.name for path in found if not path.is_file()]
    if missing:
        raise ReleaseError(f"Missing: {', '.join(missing)}.")
    return found


def check_unchanged(files: list[Path]) -> None:
    """What goes up is what was tested: hash again what has a fingerprint beside it."""
    for path in files:
        if path.suffix == ".sha256" or not path.with_name(f"{path.name}.sha256").is_file():
            continue
        written = path.with_name(f"{path.name}.sha256").read_text(encoding="ascii")
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != written:
                raise ReleaseError(f"{path.name} changed after its fingerprint was written.")


def gh(*args: str) -> str:
    command = ["gh", *args]
    done = subprocess.run(command, check=False, cwd=ROOT, capture_output=True, encoding="utf-8")
    if done.returncode != 0:
        raise ReleaseError(f"gh {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def draft(out: Path) -> None:
    """A draft only: nothing here publishes, marks a latest release or replaces one."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.version import releases

    version = check_release()
    files = draft_files(out)
    check_unchanged(files)
    tag = f"v{version}"
    repository = os.environ["GITHUB_REPOSITORY"]
    # Drafts are listed too, and GitHub would let a second draft carry the same tag.
    there = gh(
        "api", f"repos/{repository}/releases?per_page=100", "--paginate", "--jq", ".[].tag_name"
    )
    if tag in there.split():
        raise ReleaseError(f"A release or draft for {tag} is already there. Nothing was changed.")
    notes = out / "notes.md"
    lines = releases(NOTES.read_text(encoding="utf-8"))[0].lines
    notes.write_text("".join(f"- {line}\n" for line in lines), encoding="utf-8")
    command = ["release", "create", tag, *map(str, files), "--repo", repository]
    command += ["--draft", "--verify-tag", "--latest=false"]
    command += ["--title", f"Solid Engine {version}", "--notes-file", str(notes)]
    gh(*command)
    print(f"Draft {tag} holds: {', '.join(path.name for path in files)}. Nothing was published.")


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
    print("Nothing was signed or published.")


def main(argv: list[str]) -> int:
    if sys.platform != "win32" or len(argv) not in (1, 2, 3):
        print(__doc__)
        return 2
    import build_windows

    try:
        if len(argv) == 1:
            release(Path(argv[0]).resolve())
        elif len(argv) == 2 and argv[0] == "--draft":
            draft(Path(argv[1]).resolve())
        elif len(argv) == 3 and argv[0] == "--compare":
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
