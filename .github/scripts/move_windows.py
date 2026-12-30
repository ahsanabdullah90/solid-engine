"""Move a clone's data into the installed app, on Windows, with the folder ``build_windows.py`` made.

    python .github/scripts/move_windows.py <built folder>

A clone is made from the built folder itself (with a clone's launcher and without
``installed.json`` it keeps its data beside its program), filled through its own API and stopped. The installed app, another copy of the
folder, then brings that data over: once cut off and cancelled, once accepted, once cut off between
accept's two writes, and once with the old folder gone during the check start. For a throwaway
machine: it starts the app and ends its programs by force. Standard library only.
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
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_windows import environment, show_logs, wait

KEY = "made-up-value-for-the-move-test"
RUNNING = r"is running at http://localhost:(\d+)"
ASKING = r"waiting for your answer at http://localhost:(\d+)"


def ask(port: str, path: str, data: dict | None = None, method: str | None = None):
    """The status and the answer of one request to this computer."""
    request = urllib.request.Request(
        f"http://localhost:{port}{path}",
        data=None if data is None else json.dumps(data).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Solid-Request": "1",
            **({"X-Solid-Confirm": "save"} if method == "PATCH" else {}),
        },
        method=method or ("GET" if data is None else "POST"),
    )
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with direct.open(request, timeout=120) as answer:
            body = answer.read().decode("utf-8")
            return answer.status, json.loads(body) if body.startswith(("{", "[")) else body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def expect(port: str, path: str, data: dict | None = None, method: str | None = None):
    status, said = ask(port, path, data, method)
    if status >= 300:
        raise SystemExit(f"{path} answered {status}: {str(said)[:400]}")
    return said


class App:
    """One copy of the app: a clone, or the installed app with a data folder of its own."""

    def __init__(self, program: Path, scratch: Path, home: Path, *, installed: bool) -> None:
        self.program = program
        self.env = environment(home)
        self.data = Path(self.env["LOCALAPPDATA"]) / "SolidEngineData" if installed else program
        self.cwd = scratch
        self.seen = 0  # letters of the log already dealt with

    def python(self, *words: str, check: bool = True) -> subprocess.CompletedProcess:
        command = [str(self.program / "python" / "python.exe"), *words]
        # To a file, not a pipe: a database started by the command would hold the pipe open.
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace", dir=self.cwd) as out:
            done = subprocess.run(
                command,
                cwd=self.program / "backend",
                env=self.env,
                check=False,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=600,
            )
            out.seek(0)
            done.stdout = out.read()
        if check and done.returncode:
            raise SystemExit(f"{words[:2]} ended with {done.returncode}: {done.stdout[-600:]}")
        return done

    def said(self) -> str:
        log = self.data / ".solid_logs" / "supervisor.log"
        return log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""

    def launch(self) -> None:
        self.seen = len(self.said())
        subprocess.run(
            [str(self.program / "SolidEngine.exe"), "--no-window"],
            cwd=self.cwd,
            env=self.env,
            check=True,
            timeout=60,
        )

    def port(self, pattern: str) -> str:
        """The port of the next such line in the log, which is then dealt with."""

        # "Stopped" is not a failure here: the app stops and starts again after an answer.
        found = wait(f"'{pattern}'", lambda: re.search(pattern, self.said()[self.seen :]), 900)
        self.seen += found.end()
        return found[1]

    def stop(self) -> None:
        self.python("scripts/run_app.py", "stop", check=False)

    def cut(self) -> None:
        """As a power cut: every program of this copy ends at once."""
        script = (
            "Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith("
            f"'{self.program}\\', 'OrdinalIgnoreCase') }} | Stop-Process -Force"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            check=False,
            timeout=120,
        )

    def refusal(self) -> str:
        """What a clone says when asked to start its database: empty when it may."""
        done = self.python("scripts/local_services.py", "start", check=False)
        self.python("scripts/local_services.py", "stop", check=False)
        return done.stdout if done.returncode else ""


def make_clone(built: Path, scratch: Path) -> tuple[Path, str]:
    """A clone with a watched folder and a stored key in its own database, stopped."""
    clone = scratch / "template"
    shutil.copytree(built, clone)
    (clone / "installed.json").unlink()
    # A clone reads its version from the project file, which the package does not hold.
    shutil.copyfile(
        Path(__file__).resolve().parents[2] / "backend" / "pyproject.toml",
        clone / "backend" / "pyproject.toml",
    )
    (clone / "SolidEngine.bat").write_text("rem a clone's launcher\n", encoding="utf-8")
    (clone / ".solid_runtime").mkdir(exist_ok=True)
    for name in ("postgres", "redis"):  # where a clone looks for its programs
        (clone / "bundled" / name).rename(clone / ".solid_runtime" / name)
    # A clone brings its libraries up to date at a start. This one has them and has no internet.
    (clone / "backend" / "scripts" / "refresh_libs.py").write_text("", encoding="utf-8")
    watched = scratch / "watched"
    watched.mkdir()
    (watched / "harbour.txt").write_text("the invoice for the harbour works", encoding="utf-8")
    app = App(clone, scratch, scratch / "home-clone", installed=False)
    try:
        app.launch()
        port = app.port(RUNNING)
        root = expect(port, "/api/roots", {"name": "Moved", "root_path": str(watched)})
        expect(port, "/api/settings/api-keys", {"deepseek": KEY}, "PATCH")
    except BaseException:
        show_logs(clone)
        raise
    finally:
        app.stop()
    return clone, root["id"]


# The move's own files in the old copy, and its logs.
OWN = (".solid_moving.json", ".solid_moving.lock", ".solid_logs/")
# Saving the safety copy runs the old copy's database where it is, so PostgreSQL writes there: its
# control file, write-ahead log, statistics, start options, catalog caches and data pages.
DATABASE = ".solid_runtime/pgdata/"


def snapshot(clone: Path) -> dict[str, str]:
    """Every file of the old copy that the screen promises to leave as it is, with its SHA-256."""
    found = {}
    for path in clone.rglob("*"):
        name = path.relative_to(clone).as_posix()
        if path.is_file() and not name.startswith((*OWN, DATABASE)):
            with path.open("rb") as handle:
                found[name] = hashlib.file_digest(handle, "sha256").hexdigest()
    return found


def unchanged(before: dict[str, str], clone: Path) -> None:
    after = snapshot(clone)
    if changed := sorted({name for name, _ in set(before.items()) ^ set(after.items())}):
        raise SystemExit(f"The move changed files of the old copy: {changed[:20]}")


class Trial:
    """A fresh clone and a fresh installed app."""

    def __init__(self, folder: Path, built: Path, template: Path, scratch: Path) -> None:
        folder.mkdir()
        shutil.copytree(template, folder / "clone")
        shutil.copytree(built, folder / "program")
        self.clone = App(folder / "clone", scratch, folder / "home-clone", installed=False)
        self.app = App(folder / "program", scratch, folder / "home", installed=True)

    def begin(self) -> str:
        """Start the installed app and ask it to bring the clone over."""
        self.app.launch()
        port = self.app.port(ASKING)
        expect(port, "/api/move/begin", {"folder": str(self.clone.program), "models": False})
        return port

    def to_check(self) -> str:
        port = self.app.port(RUNNING)
        said = expect(port, "/api/move/check")
        if said["state"] != "check":
            raise SystemExit(f"Not at the check start: {said}")
        return port

    def data_is_there(self, port: str, root: str) -> None:
        if root not in json.dumps(expect(port, "/api/roots")):
            raise SystemExit("The watched folder did not come over.")
        keys = expect(port, "/api/settings/api-keys")
        if not keys["deepseek"]["configured"]:
            raise SystemExit("The stored key did not come over.")

    def done(self, port: str) -> None:
        said = expect(port, "/api/move/check")
        if said["state"] != "done":
            raise SystemExit(f"The move is not finished: {said}")


def cancelled_after_a_cut(trial: Trial, root: str, scratch: Path) -> None:
    before = snapshot(trial.clone.program)
    first = trial.begin()

    def under_way() -> bool:
        try:
            return ask(first, "/api/move")[1]["step"] is not None
        except OSError:
            return True  # quicker than this test: the move part is over

    wait("the move to be under way", under_way, 120)
    trial.app.cut()  # during the move, wherever it has got to
    journal = trial.app.data / "move.json"
    step = json.loads(journal.read_text("utf-8"))["state"] if journal.is_file() else "none"
    late = " (the move was already over)" if step == "switched" else ""
    print(f"The cut fell on the step: {step}{late}", flush=True)
    trial.app.launch()

    def goes_on() -> str | None:
        new = trial.app.said()[trial.app.seen :]
        if found := re.search(RUNNING, new):
            return found[1]
        if asking := re.search(ASKING, new):
            with contextlib.suppress(OSError):  # the move part has just ended
                status, said = ask(asking[1], "/api/move")
                if status != 200 or said["running"]:
                    return None
                if said["question"] == "resume":
                    ask(asking[1], "/api/move/resume", {})
                else:  # cut off before the old copy was marked
                    wanted = {"folder": str(trial.clone.program), "models": False}
                    ask(asking[1], "/api/move/begin", wanted)
        return None

    port = wait("the move to reach the check start", goes_on, 900)
    trial.app.seen = len(trial.app.said())
    trial.data_is_there(port, root)
    if ask(port, "/api/roots", {"name": "No", "root_path": str(scratch)})[0] != 409:
        raise SystemExit("A change was taken before the move was accepted.")
    expect(port, "/api/move/cancel", {})
    port = trial.app.port(ASKING)
    if expect(port, "/api/move")["question"] != "offer":
        raise SystemExit("After a cancel the move is not offered again.")
    trial.app.stop()
    unchanged(before, trial.clone.program)  # before its database is started again, below
    if said := trial.clone.refusal():
        raise SystemExit(f"After a cancel the old copy does not start: {said}")


def accepted(trial: Trial, root: str) -> None:
    before = snapshot(trial.clone.program)
    trial.begin()
    port = trial.to_check()
    expect(port, "/api/move/accept", {})
    port = trial.app.port(RUNNING)  # the supervisor started the app again
    trial.done(port)
    trial.data_is_there(port, root)
    trial.app.stop()
    unchanged(before, trial.clone.program)
    if "has moved" not in trial.clone.refusal():
        raise SystemExit("After accept the old copy still starts.")


def cut_inside_accept(trial: Trial, root: str) -> None:
    trial.begin()
    trial.to_check()
    trial.app.stop()
    # Accept writes the old copy's marker, then its own journal. The power goes between the two.
    trial.app.python(
        "-c",
        "import sys; from pathlib import Path; from app import move_state as m; "
        "m.write_marker(Path(sys.argv[1]), m.Marker(m.MOVED, sys.argv[2], False))",
        str(trial.clone.program),
        str(trial.app.data),
    )
    trial.app.launch()
    port = trial.app.port(RUNNING)
    trial.done(port)
    trial.data_is_there(port, root)
    trial.app.stop()


def old_folder_gone(trial: Trial, root: str) -> None:
    trial.begin()
    trial.to_check()
    trial.app.stop()
    away = trial.clone.program.with_name("away")
    trial.clone.program.rename(away)  # deleted, or its drive off
    trial.app.launch()
    port = trial.app.port(ASKING)
    said = expect(port, "/api/move")
    if not (said["old_folder_gone"] and said["can_keep"]):
        raise SystemExit(f"A finished copy is not offered to be kept: {said}")
    expect(port, "/api/move/keep", {"confirmed": True})
    port = trial.app.port(RUNNING)
    trial.done(port)
    trial.data_is_there(port, root)
    trial.app.stop()
    away.rename(trial.clone.program)  # it comes back
    trial.app.launch()
    trial.app.port(RUNNING)
    trial.app.stop()
    if "has moved" not in trial.clone.refusal():
        raise SystemExit("The old copy came back and still starts.")


def exercise(built: Path, scratch: Path) -> None:
    template, root = make_clone(built, scratch)
    print("The clone holds a watched folder and a stored key.", flush=True)
    cases = {
        "cut-and-cancel": lambda trial: cancelled_after_a_cut(trial, root, scratch),
        "accept": lambda trial: accepted(trial, root),
        "cut-in-accept": lambda trial: cut_inside_accept(trial, root),
        "old-folder-gone": lambda trial: old_folder_gone(trial, root),
    }
    for number, (name, case) in enumerate(cases.items()):
        print(f"== {name}", flush=True)
        folder = scratch / str(number)  # short: Windows has a limit on the length of a path
        trial = Trial(folder, built, template, scratch)
        try:
            case(trial)
        except BaseException:
            show_logs(trial.app.data)
            trial.app.cut()  # ours: nothing is left running on the machine
            raise
        print(f"ok  {name}", flush=True)
        shutil.rmtree(folder, ignore_errors=True)  # our own folder


def main(argv: list[str]) -> int:
    if len(argv) != 1 or sys.platform != "win32" or not os.environ.get("CI"):
        print(__doc__)
        return 2
    # Not tempfile.mkdtemp: see smoke_windows.py.
    scratch = Path(tempfile.gettempdir()).resolve() / f"solid-move-{os.getpid()}"
    scratch.mkdir()
    try:
        exercise(Path(argv[0]).resolve(), scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)  # our own folder
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
