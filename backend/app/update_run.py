"""Updating an installed app from a package file the person has: nothing is fetched.

``app.updater`` holds the order of the steps and survives a cut. This module is what the steps do,
on an installed app: ``Update.exe`` swaps the program folder, the database is copied before and
put back when the new version does not start. It is used by ``run_app.py update <file> <sha256>``
and at every start of an installed app, before any part of it runs.

It imports nothing that needs a third-party library: what needs one runs as a script of its own.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import paths, updater

KEEP_OLD_PACKAGE = 7 * 24 * 3600  # seconds after a version is accepted
SPARE_BYTES = 500 * 1024**2
HEALTH_WITHIN = 180.0


class Refused(Exception):
    """The update is not started; the text is for the person. Nothing was changed."""


def updates_dir() -> Path:
    return paths.DATA_HOME / "updates"


def journal_file() -> Path:
    return updates_dir() / "journal.json"


def numbers(version: str) -> tuple[int, int, int]:
    """The three numbers versions are ordered by. A commit id after ``+`` does not count."""
    found = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version.split("+")[0])
    if not found:
        raise Refused(f"The version {version!r} is not three numbers.")
    return (int(found[1]), int(found[2]), int(found[3]))


def running_version() -> str:
    note = json.loads((paths.PROGRAM_DIR / paths.INSTALL_NOTE).read_text(encoding="utf-8-sig"))
    return str(note["version"]).split("+")[0]


def sha256_of(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def package_version(package: Path) -> str:
    try:
        with zipfile.ZipFile(package) as packed:
            name = next(n for n in packed.namelist() if n.endswith(".nuspec") and "/" not in n)
            described = packed.read(name).decode("utf-8-sig", "replace")
    except (OSError, zipfile.BadZipFile, StopIteration) as exc:
        raise Refused(f"{package.name} is not an update package.") from exc
    found = re.search(r"<version>\s*([^<\s]+)\s*</version>", described)
    if not found or "<id>SolidEngine</id>" not in described:
        raise Refused(f"{package.name} is not a Solid Engine package.")
    return found[1]


def check_package(package: Path, sha256: str, running: str) -> str:
    """The package's version, when it is the file the person meant and newer than this one."""
    if not package.is_file():
        raise Refused(f"There is no file {package.name}.")
    if sha256_of(package) != sha256.strip().lower():
        raise Refused("The file does not have the fingerprint you gave. It was not used.")
    version = package_version(package)
    if numbers(version) <= numbers(running):
        raise Refused(f"The file holds version {version}; this is version {running}.")
    return version


def _kept(version: str) -> Path:
    return updates_dir() / f"{version}.nupkg"


def keep(package: Path, version: str, expected: str | None = None) -> None:
    """A copy of our own with its fingerprint: Velopack removes packages as it likes. With
    ``expected``, only a copy that has that fingerprint is kept: the file may have changed since
    it was checked."""
    target = _kept(version)
    part = target.with_name(target.name + ".tmp")
    try:
        updates_dir().mkdir(parents=True, exist_ok=True)
        shutil.copyfile(package, part)
        digest = sha256_of(part)
        if expected is not None and digest != expected.strip().lower():
            raise Refused("The file changed while it was being copied. It was not used.")
        os.replace(part, target)
        target.with_suffix(".sha256").write_text(digest, encoding="ascii")
    except OSError as exc:
        why = exc.strerror or type(exc).__name__  # its own text holds full paths
        raise Refused(f"The package could not be kept ({why}). Nothing was changed.") from exc
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)  # our own half-made copy


def require_room(old: Path, new: Path) -> None:
    """Both packages are kept and the new program is unpacked. The database copy checks its own."""
    with zipfile.ZipFile(new) as packed:
        unpacked = sum(entry.file_size for entry in packed.infolist())
    need = old.stat().st_size + new.stat().st_size + unpacked + SPARE_BYTES
    free = shutil.disk_usage(paths.DATA_HOME).free
    if free < need:
        raise Refused(
            f"There is not enough room for this update: it needs {need // 1024**2} MB and "
            f"{free // 1024**2} MB are free. Nothing was changed."
        )


def kept(version: str) -> Path:
    """The kept package of a version, after checking it is still the file that was kept."""
    package = _kept(version)
    try:
        wanted = package.with_suffix(".sha256").read_text(encoding="ascii").strip()
    except OSError as exc:
        raise updater.UpdaterError(f"No package of version {version} is kept.") from exc
    if not package.is_file() or sha256_of(package) != wanted:
        raise updater.UpdaterError(f"The kept package of version {version} is damaged.")
    return package


def installed_package(version: str) -> Path:
    """The package of the version that runs: our own copy from the update that brought it, else
    what the installer left. ``Update.exe`` keeps nothing of a package it is handed."""
    with contextlib.suppress(updater.UpdaterError):
        return kept(version)
    found = paths.PROGRAM_ROOT / "packages" / f"SolidEngine-{version}-full.nupkg"
    if not found.is_file():
        raise Refused(
            f"The package of this version ({version}) is not on this PC, so there would be no way "
            "back. Run this version's Setup.exe again, then update."
        )
    return found


def hand_over(package: Path, environment: dict[str, str]) -> None:
    """Start ``Update.exe``: it waits for this process to end, swaps, and starts the app again."""
    update_exe = paths.PROGRAM_ROOT / "Update.exe"
    command = [str(update_exe), "--silent", "apply", "--waitPid", str(os.getpid())]
    command += ["--package", str(package)]
    quiet: dict[str, Any] = {
        "cwd": paths.DATA_HOME,  # never in the folder that is about to be renamed
        "env": environment,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform != "win32":
        subprocess.Popen(command, start_new_session=True, **quiet)
        return
    try:  # outside a job that would close it with this process
        subprocess.Popen(command, creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB, **quiet)
    except PermissionError:  # in a job that lets nothing out: it then goes where this one goes
        subprocess.Popen(command, **quiet)


def void(_: object) -> None:
    """For a step whose answer the caller has no use for."""


def parts(script: Callable[..., str | None], check_api: Callable[[int], None]) -> updater.Parts:
    """``script`` runs one of ``backend/scripts`` and returns what it hands over. ``check_api``
    starts the API alone on a port and raises when it does not answer."""
    as_started = dict(os.environ)  # what the new start gets: nothing this run added

    def stop() -> None:
        script("local_services.py", "stop")

    def database_only() -> int:
        """The database and Redis, and the port the app would use. "prepare" stops any of ours
        that run, so calling this again is safe."""
        plan = script("local_services.py", "prepare")
        if not plan:
            raise updater.UpdaterError("The start was not prepared.")
        script("local_services.py", "start")
        script("local_services.py", "ready")
        return int(json.loads(plan)["api_port"])

    def check_start() -> None:
        check_api(database_only())  # also after going back, when nothing else started them

    def take_copy() -> str:
        copy = script("local_services.py", "update-copy")
        if not copy:
            raise updater.UpdaterError("The database copy was not handed over.")
        return json.loads(copy)["dump"]

    def apply(version: str) -> None:
        hand_over(kept(version), as_started)

    def migrate() -> None:
        script("migrate.py")

    def restore_copy(dump: str) -> None:
        script("local_services.py", "update-restore", dump)

    return updater.Parts(
        stop=stop,
        database_only=lambda: void(database_only()),
        take_copy=take_copy,
        apply_package=apply,
        migrate=migrate,
        check_start=check_start,
        put_back_package=apply,
        restore_copy=restore_copy,
    )


def ready(package: Path, sha256: str) -> tuple[str, str, Path]:
    """Every check, changing nothing. Returns both versions and the old version's package."""
    if paths.BUNDLED_DIR is None:
        raise Refused("Only the installed app is updated this way.")
    old = running_version()
    journal = updater.read_journal(journal_file())
    if journal is not None and journal.state in (updater.UPDATING, updater.GOING_BACK):
        raise Refused("An update is not finished. Start the app first.")
    new = check_package(package, sha256, old)
    before = installed_package(old)
    require_room(before, package)
    return old, new, before


def begin(package: Path, sha256: str) -> tuple[str, str]:
    """Everything that can refuse, before anything is stopped. Returns (old, new) versions."""
    old, new, before = ready(package, sha256)
    keep(before, old)
    keep(package, new, sha256)
    for other in updates_dir().glob("*.nupkg"):  # our own copies: one version to go back to
        if other.stem not in (old, new):
            other.unlink(missing_ok=True)
            other.with_suffix(".sha256").unlink(missing_ok=True)
    return old, new


def at_start(steps: updater.Parts) -> str:
    """Before any part of the app runs. ``updater.EXIT``: end now, a swap was handed over."""
    path = journal_file()
    if not path.exists():
        return updater.START
    result = updater.recover(path, running_version(), steps)
    if result == updater.START:
        tidy(path)
    return result


def gone_back_news() -> str | None:
    """What to tell the person, once, when an update was undone."""
    path = journal_file()
    journal = updater.read_journal(path)
    if journal is None or journal.state != updater.GONE_BACK or journal.told:
        return None
    with contextlib.suppress(OSError):  # told again at the next start, then
        updater.mark_told(path)
    return _gone_back(journal)


def _gone_back(journal: updater.Journal) -> str:
    text = (
        f"The update to {journal.new} did not work. This is still version {journal.old}, and your "
        f"data is as before.\nWhat failed: {journal.failure}"
    )
    if journal.old_check_failure:
        text += f"\nThe check of this version afterwards also failed: {journal.old_check_failure}"
    return text


def _write(name: str, content: dict[str, Any]) -> None:
    updates_dir().mkdir(parents=True, exist_ok=True)
    part = updates_dir() / f"{name}.tmp"
    part.write_text(json.dumps(content), encoding="utf-8")
    os.replace(part, updates_dir() / name)


def ask(package: Path, sha256: str) -> None:
    """Leave the request for the supervisor, which runs the update once the app has stopped."""
    _write("request.json", {"package": str(package), "sha256": sha256})


def take_request() -> tuple[Path, str] | None:
    """The request, removed as it is read: a request is tried once."""
    request = updates_dir() / "request.json"
    try:
        content = json.loads(request.read_text(encoding="utf-8"))
        request.unlink()  # our own note
        return Path(content["package"]), str(content["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def note_refusal(text: str) -> None:
    """Why the update that was asked for did not happen, for the screen."""
    with contextlib.suppress(OSError):  # the log has it too
        _write("result.json", {"text": text})


def last_result() -> tuple[bool, str] | None:
    """(it worked, what to show) of the latest update or refusal."""
    journal_path = journal_file()
    result = updates_dir() / "result.json"
    try:
        journal = updater.read_journal(journal_path)
        if result.is_file() and (
            journal is None or result.stat().st_mtime >= journal_path.stat().st_mtime
        ):
            return False, str(json.loads(result.read_text(encoding="utf-8"))["text"])
    except (OSError, ValueError, KeyError, updater.UpdaterError):
        return None
    if journal is None:
        return None
    if journal.state == updater.ACCEPTED:
        return True, f"Updated from version {journal.old} to {journal.new}."
    if journal.state == updater.GONE_BACK:
        return False, _gone_back(journal)
    return None


def tidy(path: Path) -> None:
    """Once a version has been accepted for a week, the package of the one before it goes."""
    journal = updater.read_journal(path)
    if journal is None or journal.state != updater.ACCEPTED:
        return
    if time.time() - path.stat().st_mtime < KEEP_OLD_PACKAGE:
        return
    for name in (f"{journal.old}.nupkg", f"{journal.old}.sha256"):
        with contextlib.suppress(OSError):
            (updates_dir() / name).unlink()  # our own copy of a program package
