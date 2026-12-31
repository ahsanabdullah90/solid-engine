"""``start`` and ``stop`` the app. Run through ``scripts/run_app.py``.

The work before a start (libraries, database files, ports, the database update) needs the app's
libraries, so it is done by the scripts, as programs of their own.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from app import load_state, update_run, updater
from app.paths import DATA_HOME, LOG_DIR, MOVE_DONE_FILE, PROGRAM_DIR, RESTART_FILE, STATUS_DIR
from app.supervisor import core, ending, lock, logs, parts, servers, tie

SCRIPTS = parts.BACKEND_DIR / "scripts"
STOP_FILE = LOG_DIR / "stop.request"  # also written by the Stop button (SOLID_STOP_FILE)
PIDS_FILE = LOG_DIR / "pids.json"  # who runs, for the checks before a move of the data
PORTS_FILE = LOG_DIR / "ports.json"
FULL_DRIVE_FILE = STATUS_DIR / "full_drive.json"  # read by the API for the screen
PLAN = "SOLID_PLAN "  # before what scripts/local_services.py prepare hands over
STOP_COMMAND_WAIT = 300.0
_BROWSERS = (  # on Windows: the folder's variable, and the program in it
    ("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
    ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe"),
    ("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
    ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
)
# The names stop.ps1 and the checks for leftover parts know them by.
_LISTED_AS = {"api": "fastapi", "worker": "arq", "watcher": "watcher"}


class CannotStart(Exception):
    """A step before the start failed; the text is for the person."""


class Out:
    """What the supervisor says: to the console and to its log."""

    def __init__(self) -> None:
        self.log = logs.Log(LOG_DIR / "supervisor.log")

    def __call__(self, text: str, *, stamp: bool = True) -> None:
        when = time.strftime("%Y-%m-%d %H:%M:%S ") if stamp else ""
        self.log.write(f"{when}{text}\n".encode("utf-8", "replace"))
        with contextlib.suppress(OSError, ValueError):  # the terminal may be gone
            print(text, flush=True)


def step(say: Out, script: str, *args: str) -> str | None:
    """Run a script and show what it says. Returns what it handed over, if anything.

    Raises CannotStart, with the script's own words, when it fails.
    """
    command = [sys.executable, str(SCRIPTS / script), *args]
    # In the terminal's session, so that Ctrl+C reaches a long install too.
    running = subprocess.Popen(
        tie.command(command, signal.SIGTERM),
        cwd=parts.BACKEND_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        # Its output is a pipe: without this, a folder name with unusual letters ends it.
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        **tie.options(own_session=False),
    )
    handed: str | None = None
    failed: list[str] = []
    assert running.stdout
    with running.stdout as output:
        for said in output:
            line = said.rstrip("\n")
            if line.startswith(PLAN):
                handed = line.removeprefix(PLAN)
                continue
            if line.startswith(("ERROR:", "STOPPED:")) or failed:
                failed.append(line)
            say(line, stamp=False)
    if running.wait() != 0:
        why = "\n".join(failed[:8]) or f"{script} failed. See {say.log.path}."
        raise CannotStart(why)
    return handed


def build(plan: dict[str, Any], python: str) -> list[core.Part]:
    """The parts to run, in the order to start them."""
    wanted: list[core.Part] = []
    if database := plan["database"]:
        wanted.append(
            servers.database(
                Path(database["binaries"]),
                Path(database["data"]),
                database["port"],
                log=Path(database["log"]),
            )
        )
    if redis := plan["redis"]:
        wanted.append(
            servers.redis(
                redis["server"],
                Path(redis["data"]),
                redis["port"],
                log=Path(redis["log"]),
                password=redis["password"],
                options=redis["options"],
            )
        )
    wanted.append(parts.api(python, plan["api_port"], log=LOG_DIR / "fastapi.log"))
    if not plan["move_unfinished"]:  # until the move is accepted, nothing works on its own
        wanted.append(parts.worker(python, log=LOG_DIR / "arq.log"))
        wanted.append(parts.watcher(python, log=LOG_DIR / "watcher.log"))
    return wanted


class Listed:
    """Keeps pids.json naming this supervisor and the parts that run."""

    def __init__(self, wanted: Sequence[core.Part]) -> None:
        self._parts = wanted
        self._written: list[dict[str, Any]] = []

    def __call__(self) -> None:
        running = [{"name": "supervisor", "pid": os.getpid()}]
        for part in self._parts:
            if part.name in _LISTED_AS and (pid := getattr(part, "pid", None)):
                running.append({"name": _LISTED_AS[part.name], "pid": pid})
        if running != self._written:
            with contextlib.suppress(OSError):
                PIDS_FILE.write_text(json.dumps(running), encoding="utf-8")
                self._written = running


def open_window(url: str) -> None:
    """A browser window on the app, which stays open whatever happens to the app."""
    if sys.platform == "win32":
        for folder, program in _BROWSERS:
            found = Path(os.environ.get(folder) or "-", program)
            if found.is_file():
                return _leave_running([str(found), f"--app={url}"])
        # The default browser, opened by a program that is itself left running.
        return _leave_running(["rundll32", "url.dll,FileProtocolHandler", url])
    for name in ("google-chrome", "chromium", "microsoft-edge"):
        if found := shutil.which(name):
            return _leave_running([found, f"--app={url}"])
    if sys.platform == "darwin":
        if Path("/Applications/Google Chrome.app").is_dir():
            return _leave_running(["open", "-na", "Google Chrome", "--args", f"--app={url}"])
        return _leave_running(["open", url])
    if found := shutil.which("xdg-open"):
        return _leave_running([found, url])
    import webbrowser

    webbrowser.open(url)


def _leave_running(command: list[str]) -> None:
    """Start a program that does not end with the app."""
    apart: dict[str, Any] = {"start_new_session": True}
    if sys.platform == "win32":  # outside the job that closes all the supervisor started
        apart = {"creationflags": subprocess.CREATE_BREAKAWAY_FROM_JOB}
    with contextlib.suppress(OSError):
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **apart,
        )


def _app_url() -> str | None:
    try:
        return f"http://localhost:{json.loads(PORTS_FILE.read_text(encoding='utf-8'))['api_port']}"
    except (OSError, ValueError, KeyError, TypeError):
        return None


def tightest(folders: Sequence[Path]) -> tuple[int, str] | None:
    """The least free space among the drives of these folders, and which one it is."""
    least: tuple[int, str] | None = None
    for folder in folders:
        there = next((f for f in (folder, *folder.parents) if f.exists()), None)
        if there is None:
            continue
        try:
            free = shutil.disk_usage(there).free
        except OSError:
            continue
        if least is None or free < least[0]:
            least = free, folder.anchor if sys.platform == "win32" else str(there)
    return least


def note_full_drive(where: str | None) -> None:
    """Say on the screen which full drive stopped the reading and sorting, or that none has."""
    with contextlib.suppress(OSError):  # the screen then only misses the line
        if where is None:
            FULL_DRIVE_FILE.unlink(missing_ok=True)  # our own note
        else:
            FULL_DRIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
            FULL_DRIVE_FILE.write_text(json.dumps({"drive": where}), encoding="utf-8")


def installed() -> bool:
    """An installed app: its data is outside its program folder, and it may have no console."""
    return DATA_HOME.resolve() != PROGRAM_DIR.resolve()


def start(*, window: bool, show: Callable[[str], None]) -> int:
    say = Out()

    def alert(text: str) -> None:
        # On Windows the console closes with the app; an installed app may have none at all.
        if sys.platform == "win32" or installed() or sys.stderr is None:
            threading.Thread(target=show, args=(text,), name="alert").start()

    try:
        as_started = dict(os.environ)
        shown: set[str] = set()  # the addresses a browser window was opened on
        while True:
            code = _start(say, alert, window=window, shown=shown)
            if code == 0 and RESTART_FILE.exists():  # a move was accepted or cancelled
                RESTART_FILE.unlink(missing_ok=True)  # our own request file
                os.environ.clear()
                os.environ.update(as_started)
                continue
            # The update card left a request and asked the app to stop.
            asked = update_run.take_request() if installed() else None
            if asked is None:
                return code
            if code != 0:
                update_run.note_refusal("The app did not stop cleanly, so nothing was updated.")
                return code
            os.environ.clear()  # the new version is started without what this run added
            os.environ.update(as_started)
            shown.clear()  # the card's window says nothing after a refusal: open one again
            try:
                if update(*asked) == 0:
                    return 0
            except Exception:  # the file taken away, say: the app must not be left stopped
                say.log.write(traceback.format_exc().encode("utf-8", "replace"))
                text = f"The update stopped after an error. The details are in {say.log.path.name}."
                say(text, stamp=False)
                update_run.note_refusal(text)
    except Exception:  # whatever it is, a person has to be able to find out
        say.log.write(traceback.format_exc().encode("utf-8", "replace"))
        text = f"Solid Engine stopped after an error. The details are in {say.log.path}."
        say(text)
        alert(text)
        return 1


def _start(
    say: Out, alert: Callable[[str], None], *, window: bool, shown: set[str] | None = None
) -> int:
    shown = set() if shown is None else shown
    held = lock.app_lock()
    if not held.acquire():
        url = _app_url()
        say(f"Solid Engine is already running{f' at {url}' if url else ''}.")
        if url and window:
            open_window(url)
        return 0

    if installed():  # an update that was handed over is finished, or undone, before anything runs
        update_run.take_request()  # left by a run that never got to it: not to be acted on now
        try:
            if update_run.at_start(_update_parts(say)) == updater.EXIT:
                held.release()
                return 0
            if news := update_run.gone_back_news():
                say(news, stamp=False)
                alert(news)
        except (updater.UpdaterError, CannotStart) as exc:
            held.release()
            say(str(exc), stamp=False)
            alert(str(exc))
            return 1

    asked: list[int] = []
    closing = ending.Ending(
        lambda: say.log.write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} Windows asked the app to close.\n".encode()
        )
    )
    try:
        tie.tie_to_this_process()
        STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
        STOP_FILE.unlink(missing_ok=True)  # our own file, left by an earlier run
        RESTART_FILE.unlink(missing_ok=True)  # likewise
        os.environ["SOLID_STOP_FILE"] = str(STOP_FILE)
        os.environ["PYTHONUNBUFFERED"] = "1"  # what the parts print is in the log at once
        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            if number := getattr(signal, name, None):
                signal.signal(number, lambda got, _frame: asked.append(got))
        ending.listen(closing)

        def stopping() -> bool:
            return bool(asked) or closing.asked.is_set() or STOP_FILE.exists()

        if installed():
            moved = _move_first(say, alert, stopping, closing, window=window, shown=shown)
            if moved is None:
                return 1
            if stopping():
                return 0

        try:
            step(say, "local_services.py", "check-running")
            if not installed():  # an installed app has its libraries and screens: no download
                step(say, "refresh_libs.py")
            handed = step(say, "local_services.py", "prepare")
            if handed is None:
                raise CannotStart("The start was not prepared. See the messages above.")
        except CannotStart as exc:
            if stopping():
                return 0
            say(str(exc), stamp=False)
            alert(str(exc))
            return 1
        if stopping():
            return 0
        plan = json.loads(handed)
        os.environ["API_PORT"] = str(plan["api_port"])
        os.environ["UI_PORT"] = str(plan["ui_port"])

        def before_the_api() -> str | None:
            try:
                step(say, "local_services.py", "ready")
                if load_state.waiting():  # another computer's copy, asked for by the app
                    step(say, "load_copy.py")
                say("Checking the database (a copy is made before any change)...")
                _update_database(say)
            except CannotStart as exc:
                return str(exc)
            return None

        url = f"http://localhost:{plan['api_port']}"

        def up() -> None:
            try:
                load_state.confirm()  # a loaded database that has been up is never swapped back
            except OSError as exc:  # a full drive must not stop an app that is running
                say(f"Could not note that the loaded database started: {exc}", stamp=False)
            say(f"Solid Engine v2 is running at {url}")
            say("Press Ctrl+C to stop all services cleanly.", stamp=False)
            if window and url not in shown:  # a window there goes on by itself
                shown.add(url)
                open_window(url)

        wanted = build(plan, sys.executable)
        note_full_drive(None)  # left by an earlier run
        written_to = [DATA_HOME, LOG_DIR]
        written_to += [Path(plan[part]["data"]) for part in ("database", "redis") if plan[part]]
        supervisor = core.Supervisor(
            wanted,
            say=say,
            alert=alert,
            stop_requested=lambda: stopping() or RESTART_FILE.exists(),
            before={"api": before_the_api},
            up=up,
            looked=Listed(wanted),
            hurried=closing.asked.is_set,
            free_space=lambda: tightest(written_to),
            full_drive=note_full_drive,
        )
        code = supervisor.run()
        for ours in (PIDS_FILE, PORTS_FILE):
            ours.unlink(missing_ok=True)
        clean = code == 0 and not supervisor.cut_off
        # The database's last save is the one made while stopping: note it, so that an older
        # copy of the folder is told apart. Not while Windows is ending the app: no time.
        if clean and not closing.asked.is_set():
            try:
                step(say, "local_services.py", "note")
            except CannotStart as exc:
                say(str(exc), stamp=False)
        say("Stopped cleanly." if clean else "Stopped.")
        return code
    finally:
        if STOP_FILE.exists() or bool(asked) or closing.asked.is_set():
            RESTART_FILE.unlink(missing_ok=True)  # a person's stop is not followed by a start
        STOP_FILE.unlink(missing_ok=True)
        held.release()
        closing.done.set()  # last: Windows may end the process from here on


def _update_database(say: Out) -> None:
    """Run the migrations. A database just loaded from a backup that fails them twice is swapped
    for the empty one it replaced; a power cut in between leaves nothing to count."""
    try:
        step(say, "migrate.py")
    except CannotStart:
        if not load_state.unconfirmed():
            raise
        try:
            step(say, "migrate.py")  # once more: what failed may have passed
        except CannotStart:
            step(say, "load_copy.py", "--back")
            step(say, "migrate.py")


MOVE_QUESTIONS = ("offer", "confirm", "resume", "leave")


def _move_first(
    say: Out,
    alert: Callable[[str], None],
    stopping: Callable[[], bool],
    closing: ending.Ending,
    *,
    window: bool,
    shown: set[str] | None = None,
) -> bool | None:
    """Before the app has a database: bringing over an old copy's data, when that is open.

    Only the move part runs until the person has settled it. True when it was run, False when
    there was nothing to ask, None when the app cannot go on.
    """
    shown = set() if shown is None else shown
    ran = False
    try:
        while not stopping():
            MOVE_DONE_FILE.unlink(missing_ok=True)  # our own request file
            handed = step(say, "local_services.py", "move-at-start")
            if handed is None or json.loads(handed)["move"] not in MOVE_QUESTIONS:
                return ran
            port = servers.free_port()
            if port is None:
                raise CannotStart("No port is free for the app's screen.")
            PORTS_FILE.write_text(json.dumps({"api_port": port}), encoding="utf-8")
            url = f"http://localhost:{port}"

            def up(url: str = url) -> None:
                say(f"Solid Engine is waiting for your answer at {url}")
                if window and url not in shown:
                    shown.add(url)
                    open_window(url)

            code = core.Supervisor(
                [parts.move(sys.executable, port, log=LOG_DIR / "move.log")],
                say=say,
                alert=alert,
                stop_requested=lambda: stopping() or MOVE_DONE_FILE.exists(),
                up=up,
                hurried=closing.asked.is_set,
            ).run()
            ran = True
            if code != 0:
                return None
    except CannotStart as exc:
        say(str(exc), stamp=False)
        alert(str(exc))
        return None
    finally:
        MOVE_DONE_FILE.unlink(missing_ok=True)
        if ran:
            PORTS_FILE.unlink(missing_ok=True)
    return ran


def _update_parts(say: Out) -> updater.Parts:
    def check_api(port: int) -> None:
        """The API alone, as the version on disk would run it: it must answer."""
        before = os.environ.get("API_PORT")
        os.environ["API_PORT"] = str(port)
        api = parts.api(sys.executable, port, log=LOG_DIR / "fastapi.log", check=True)
        try:
            api.start()
            deadline = time.monotonic() + update_run.HEALTH_WITHIN
            while not api.healthy():
                if api.exit_code() is not None or time.monotonic() > deadline:
                    raise CannotStart("The new version did not start.")
                time.sleep(0.5)
        finally:
            api.kill()
            if before is None:
                os.environ.pop("API_PORT", None)
            else:
                os.environ["API_PORT"] = before

    return update_run.parts(partial(step, say), check_api)


def update(package: Path, sha256: str) -> int:
    """Stop the app and hand the new version to the installer's updater."""
    say = Out()

    def refuse(text: str) -> int:
        say(text, stamp=False)
        update_run.note_refusal(text)  # for the update card
        return 1

    if installed():
        # While the question about an old copy is open, an update would make the database that
        # ends it, or start on a half copy.
        try:
            handed = step(say, "local_services.py", "move-at-start")
        except CannotStart as exc:
            return refuse(f"Nothing was updated. {exc}")
        if handed is None or json.loads(handed)["move"] != "normal":
            return refuse(
                "Nothing was updated. Start Solid Engine first and answer the question about "
                "your old copy's data."
            )
    try:
        old, new = update_run.begin(package, sha256)
    except (update_run.Refused, updater.UpdaterError) as exc:
        return refuse(str(exc))
    if stop() != 0:
        return refuse("Solid Engine did not stop, so nothing was updated.")
    held = lock.app_lock()
    if not held.acquire():
        return refuse("Solid Engine was started again. Nothing was updated.")
    try:
        say(f"Updating from {old} to {new}...")
        result = updater.update(update_run.journal_file(), old, new, _update_parts(say))
    except (updater.UpdaterError, CannotStart) as exc:
        return refuse(str(exc))
    finally:
        held.release()
    if result != updater.EXIT:
        news = update_run.gone_back_news()
        say(news or "Not updated.", stamp=False)
        say("Solid Engine can be started again as usual.", stamp=False)
        return 1
    say("The new version is being put in place. The app starts again by itself.")
    return 0


def stop() -> int:
    """Ask a running app to stop, and wait until it has."""
    say = Out()
    held = lock.app_lock()
    if held.acquire():
        held.release()
        say("Solid Engine is not running.")
        return 0
    STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    STOP_FILE.write_text("stop", encoding="utf-8")
    deadline = time.monotonic() + STOP_COMMAND_WAIT
    while not held.acquire():
        if time.monotonic() > deadline:
            say(f"Solid Engine did not stop. See {LOG_DIR / 'supervisor.log'}.")
            return 1
        time.sleep(0.5)
    held.release()
    say("Solid Engine stopped.")
    return 0


def main(argv: list[str], *, show: Callable[[str], None] = lambda _text: None) -> int:
    parser = argparse.ArgumentParser(prog="run_app.py")
    commands = parser.add_subparsers(dest="command", required=True)
    starting = commands.add_parser("start")
    starting.add_argument("--no-window", action="store_true")
    commands.add_parser("stop")
    updating = commands.add_parser("update")
    updating.add_argument("package", type=Path)
    updating.add_argument("sha256")
    args = parser.parse_args(argv)
    if args.command == "stop":
        return stop()
    if args.command == "update":
        return update(args.package.resolve(), args.sha256)
    with contextlib.suppress(AttributeError, ValueError):  # a console that cannot show a letter
        sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    return start(window=not args.no_window, show=show)
