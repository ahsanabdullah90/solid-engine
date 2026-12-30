"""``run_app.py``: the steps before a start, start and stop, logs and refusals.

The preparation scripts and the part are stand-ins; the programs and the lock are real.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from test_supervisor_processes import BACKEND, until

from app import move_state, run_part
from app.supervisor import logs, process, run

HARNESS = BACKEND / "tests" / "supervised_start.py"
RUN_APP = BACKEND / "scripts" / "run_app.py"
ENV = {**os.environ, "PYTHONPATH": str(BACKEND), "SOLID_NO_POPUP": "1"}

# Stand-in for the three scripts: note the step, fail if told to, hand over the plan.
SCRIPT = """
import json, sys
from pathlib import Path
folder = Path(__file__).parent
step = Path(__file__).stem + (" " + sys.argv[1] if sys.argv[1:] else "")
with (folder / "steps").open("a") as done:
    done.write(step + "\\n")
if (folder / "fails").is_file() and (folder / "fails").read_text() == step:
    print("ERROR: there is no room left.")
    print("Free some space and start again.")
    sys.exit(1)
if step == "local_services prepare" and (folder / "unreadable").is_file():
    print("SOLID_PLAN {not a plan")
elif step == "local_services prepare":
    logs = folder / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "ports.json").write_text(json.dumps({"api_port": 1234, "ui_port": 1235}))
    plan = {"database": None, "redis": None, "api_port": 1234, "ui_port": 1235,
            "move_unfinished": False, "password": "not-to-be-shown"}
    print("SOLID_PLAN " + json.dumps(plan))
"""


def load_script(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Running:
    def __init__(self, folder: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, str(HARNESS), str(folder), "start", "--no-window"],
            env=ENV,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.lines: list[str] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.process.stdout
        for line in self.process.stdout:
            self.lines.append(line.rstrip("\n"))

    def up(self) -> None:
        until(lambda: any("is running at http://localhost:1234" in x for x in self.lines), 60)

    def ended(self) -> str:
        self.process.wait(timeout=60)
        self._reader.join(10)
        return "\n".join(self.lines)


def command(folder: Path, *words: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HARNESS), str(folder), *words],
        env=ENV,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    for name in ("local_services.py", "refresh_libs.py", "migrate.py"):
        (tmp_path / name).write_text(SCRIPT, encoding="utf-8")
    yield tmp_path
    if (tmp_path / "logs").is_dir():  # an app a failed test left running
        command(tmp_path, "stop")


def test_one_start_then_stop(folder: Path) -> None:
    app = Running(folder)
    app.up()

    assert (folder / "steps").read_text().splitlines() == [
        "local_services check-running",
        "refresh_libs",
        "local_services prepare",
        "local_services ready",
        "migrate",
    ]
    until((folder / "logs" / "pids.json").is_file)
    listed = json.loads((folder / "logs" / "pids.json").read_text(encoding="utf-8"))
    assert [entry["name"] for entry in listed] == ["supervisor", "fastapi"]

    second = command(folder, "start", "--no-window")
    assert second.returncode == 0
    assert "already running at http://localhost:1234" in second.stdout

    stopped = command(folder, "stop")

    assert stopped.returncode == 0 and "Solid Engine stopped." in stopped.stdout
    output = app.ended()
    assert app.process.returncode == 0 and "Stopped cleanly." in output
    for name in ("pids.json", "ports.json", "stop.request"):
        assert not (folder / "logs" / name).exists(), name
    said = output + (folder / "logs" / "supervisor.log").read_text(encoding="utf-8")
    assert "not-to-be-shown" not in said


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such signal to send.")
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_signal_stops_it_cleanly(folder: Path, name: str) -> None:
    app = Running(folder)
    app.up()

    app.process.send_signal(getattr(signal, name))

    assert "Stopped cleanly." in app.ended() and app.process.returncode == 0


@pytest.mark.parametrize(
    "step", ["local_services check-running", "refresh_libs", "local_services prepare", "migrate"]
)
def test_a_step_that_fails_ends_the_start_with_its_words(folder: Path, step: str) -> None:
    (folder / "fails").write_text(step, encoding="utf-8")

    done = command(folder, "start", "--no-window")

    assert done.returncode == 1
    assert "ERROR: there is no room left.\nFree some space and start again." in done.stdout
    assert "is running at" not in done.stdout and not (folder / "api.log").exists()
    assert (folder / "steps").read_text().splitlines()[-1] == step


def test_an_installed_app_installs_nothing_at_a_start(folder: Path) -> None:
    (folder / "installed").touch()
    app = Running(folder)
    app.up()

    assert command(folder, "stop").returncode == 0
    app.ended()
    assert "refresh_libs" not in (folder / "steps").read_text().splitlines()
    assert not (folder / "shown").exists()


def test_an_installed_app_shows_why_a_start_failed(folder: Path) -> None:
    (folder / "installed").touch()
    (folder / "fails").write_text("migrate", encoding="utf-8")

    assert command(folder, "start", "--no-window").returncode == 1

    assert "there is no room left" in (folder / "shown").read_text(encoding="utf-8")


@pytest.mark.parametrize("trouble", ["breaks", "unreadable"])
def test_an_error_nobody_thought_of_is_logged_and_said_in_one_sentence(
    folder: Path, trouble: str
) -> None:
    (folder / "installed").touch()
    (folder / trouble).touch()

    done = command(folder, "start", "--no-window")

    log = folder / "logs" / "supervisor.log"
    sentence = f"Solid Engine stopped after an error. The details are in {log}."
    assert done.returncode == 1
    assert sentence in done.stdout and "Traceback" not in done.stdout
    assert (folder / "shown").read_text(encoding="utf-8") == sentence
    assert "Traceback" in log.read_text(encoding="utf-8")
    assert not (folder / "api.log").exists()
    assert "not running" in command(folder, "stop").stdout  # the lock was given up


def test_stop_with_nothing_running(folder: Path) -> None:
    done = command(folder, "stop")

    assert done.returncode == 0 and "not running" in done.stdout


# ------------------------------------------------------------------ logs
def held(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """As on Windows, where a file that someone holds open cannot be moved."""
    replace = os.replace

    def refuse(source: Path, target: Path) -> None:
        if Path(source).name == name or (Path(target).name == name and Path(target).exists()):
            raise PermissionError("it is open")
        replace(source, target)

    monkeypatch.setattr(logs.os, "replace", refuse)


def kept(folder: Path) -> bytes:
    return b"".join(path.read_bytes() for path in folder.iterdir())


def test_a_held_log_costs_no_old_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = logs.Log(tmp_path / "part.log", limit=10, keep=3)
    for text in (b"<first...>", b"<second..>", b"<third...>", b"<fourth..>"):
        log.write(text)
    held(monkeypatch, "part.log")  # the one being written

    for number in range(20):
        log.write(b"<more %d>" % number)

    found = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert found["part.log.1"] == b"<third...>" and found["part.log.2"] == b"<second..>"
    assert found["part.log.3"] == b"<first...>"
    assert found["part.log"].startswith(b"<fourth..><more 0>") and b"<more 19>" in found["part.log"]


def test_an_old_log_that_is_held_delays_the_move_and_loses_nothing_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = logs.Log(tmp_path / "part.log", limit=10, keep=3)
    for text in (b"<first...>", b"<second..>", b"<third...>", b"<fourth..>"):
        log.write(text)
    held(monkeypatch, "part.log.2")

    for number in range(20):
        log.write(b"<more %02d>" % number)

    found = kept(tmp_path)
    assert b"<second..>" in found and b"<third...>" in found and b"<fourth..>" in found
    assert all(b"<more %02d>" % number in found for number in range(20))
    monkeypatch.undo()
    log.write(b"<last....>")
    assert (tmp_path / "part.log.1").read_bytes().startswith((b"<fourth..>", b"<more"))


def test_a_full_log_is_moved_aside_and_only_a_few_are_kept(tmp_path: Path) -> None:
    log = logs.Log(tmp_path / "part.log", limit=10, keep=2)

    for text in (b"first...", b"second..", b"third...", b"fourth.."):
        log.write(text)

    found = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert found == {"part.log": b"fourth..", "part.log.1": b"third...", "part.log.2": b"second.."}


def test_a_log_that_cannot_be_written_loses_the_text_and_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "taken").write_text("a file where a folder is wanted", encoding="utf-8")

    logs.Log(tmp_path / "taken" / "part.log").write(b"text")


def program(tmp_path: Path, code: str) -> process.Program:
    return process.Program(
        "worker", [sys.executable, "-c", code], log=tmp_path / "part.log", healthy=lambda: True
    )


@pytest.mark.parametrize(
    "printed",
    [
        "print('x' * 100_000, flush=True); sys.stderr.write(said)",
        "sys.stderr.write(said); sys.stderr.flush(); print('x' * 100_000)",  # more comes after
        "print('x' * 100_000, end='', flush=True); sys.stderr.write(said)",  # on the same line
    ],
)
def test_a_parts_output_is_in_its_log_and_the_words_of_a_refusal_are_kept(
    tmp_path: Path, printed: str
) -> None:
    said = repr("SOLID_REFUSED It has moved.\n")
    part = program(tmp_path, f"import sys; said = {said}; {printed}; sys.exit(4)")
    part.start()
    until(lambda: part.exit_code() is not None)

    assert part.refusal() == "It has moved."
    assert (tmp_path / "part.log").read_bytes().count(b"x") == 100_000


def test_a_part_that_crashes_refused_nothing(tmp_path: Path) -> None:
    part = program(tmp_path, "raise SystemExit('crashed')")
    part.start()
    until(lambda: part.exit_code() is not None)

    assert part.refusal() is None
    part.start()  # and can be started again
    until(lambda: part.exit_code() is not None)


# ------------------------------------------------------------------ refusals
def test_the_launch_script_and_the_supervisor_know_the_same_words() -> None:
    spec = importlib.util.spec_from_file_location("run_app", RUN_APP)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    assert script.REFUSED == process.REFUSED


@pytest.mark.parametrize("words", [["part", "api"], ["start"], ["stop"]])
def test_a_refusal_while_the_app_is_imported_is_said(tmp_path: Path, words: list[str]) -> None:
    (tmp_path / "scripts").mkdir()
    shutil.copy(RUN_APP, tmp_path / "scripts" / "run_app.py")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text(
        "raise SystemExit('The installation is damaged.\\nInstall it again.')", encoding="utf-8"
    )

    done = subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / "run_app.py"), *words],
        env={**ENV, "PYTHONPATH": ""},
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 4
    mark = process.REFUSED if words[0] == "part" else ""
    assert done.stderr == f"{mark}The installation is damaged. Install it again.\n"


@pytest.mark.parametrize(
    ("words", "broken", "code", "heard"),
    [
        (["start"], "raise ValueError('nobody thought of this')", 1, "ValueError: nobody"),
        (
            ["stop"],
            "import os\nraise SystemExit(f'left: {os.environ.get(\"__PYVENV_LAUNCHER__\")}')",
            4,
            "left: None",  # what start.ps1 names the environment with goes no further
        ),
    ],
)
def test_the_launch_script_keeps_its_own_word(
    tmp_path: Path, words: list[str], broken: str, code: int, heard: str
) -> None:
    """Exit code 1 means the person was told, whatever went wrong."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(RUN_APP, tmp_path / "scripts" / "run_app.py")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text(broken, encoding="utf-8")

    done = subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / "run_app.py"), *words],
        env={**ENV, "PYTHONPATH": "", "__PYVENV_LAUNCHER__": sys.executable},
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == code
    assert heard in done.stderr


@pytest.mark.parametrize(
    ("works_on_its_own", "moved", "unfinished", "refused"),
    [
        (False, None, "not finished", None),
        (True, None, "not finished", "not finished"),
        (False, "has moved", None, "has moved"),
        (True, None, None, None),
    ],
)
def test_which_parts_a_move_keeps_from_running(
    monkeypatch: pytest.MonkeyPatch,
    works_on_its_own: bool,
    moved: str | None,
    unfinished: str | None,
    refused: str | None,
) -> None:
    monkeypatch.setattr(move_state, "clone_refusal", lambda: moved)
    monkeypatch.setattr(move_state, "unfinished_move", lambda: unfinished)

    if refused is None:
        run_part.refuse_a_copy_that_may_not_run(works_on_its_own=works_on_its_own)
    else:
        with pytest.raises(SystemExit, match=refused):
            run_part.refuse_a_copy_that_may_not_run(works_on_its_own=works_on_its_own)


# ------------------------------------------------------------------ what is run
def test_the_parts_of_a_plan(tmp_path: Path) -> None:
    server = {"port": 1, "log": str(tmp_path / "x.log"), "data": str(tmp_path / "data")}
    plan = {
        "database": {**server, "binaries": str(tmp_path)},
        "redis": {**server, "server": "redis-server", "password": "", "options": []},
        "api_port": 2,
        "move_unfinished": False,
    }

    names = [part.name for part in run.build(plan, "python")]
    assert names == ["database", "redis", "api", "worker", "watcher"]
    plan.update(database=None, redis=None, move_unfinished=True)
    assert [part.name for part in run.build(plan, "python")] == ["api"]


# ------------------------------------------------------------------ what outlives the app
LEAVES_ONE_RUNNING = """
import sys
from app.supervisor import run, tie
tie.tie_to_this_process()
program = "import sys, time; time.sleep(2); open(sys.argv[1], 'w').close()"
run._leave_running([sys.executable, "-c", program, sys.argv[1]])
"""


def test_what_is_left_running_outlives_the_supervisor(tmp_path: Path) -> None:
    """The browser window: the supervisor's end closes all else it started (on Windows)."""
    mark = tmp_path / "still here"

    subprocess.run(
        [sys.executable, "-c", LEAVES_ONE_RUNNING, str(mark)], env=ENV, check=True, timeout=60
    )

    assert until(mark.is_file, 30)


# ------------------------------------------------------------------ Windows ends the app
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows ends apps this way.")


def said(folder: Path) -> str:
    log = folder / "logs" / "supervisor.log"
    return log.read_text(encoding="utf-8") if log.is_file() else ""


# Like start.ps1: the base Python with the environment named, not the go-between.
def as_the_launcher(folder: Path) -> tuple[list[str], dict[str, str]]:
    command = [sys._base_executable, str(HARNESS), str(folder), "start", "--no-window"]
    return command, {**ENV, "__PYVENV_LAUNCHER__": sys.executable}


def stopped_at_once(folder: Path, app: Any) -> None:
    assert until(lambda: "Stopped cleanly." in said(folder), 30), said(folder)
    assert "stopping at once" in said(folder)
    app.wait(timeout=30)
    assert not (folder / "logs" / "pids.json").exists()


@windows_only
def test_closing_the_window_stops_the_app_first(folder: Path) -> None:
    terminals = load_script(BACKEND.parent / ".github" / "scripts" / "pseudo_console.py")
    command, env = as_the_launcher(folder)
    app = terminals.Terminal(command, cwd=BACKEND, env=env, log=folder / "output")
    assert until(lambda: "is running at" in said(folder), 60)

    app.close()  # what the window's X does

    stopped_at_once(folder, app)


@windows_only
def test_signing_out_stops_the_app_first(folder: Path) -> None:
    import ctypes
    from ctypes import wintypes

    from app.supervisor import ending

    command, env = as_the_launcher(folder)
    with (folder / "output").open("wb") as out:
        app = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    assert until(lambda: "is running at" in said(folder), 60)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.FindWindowExW.restype = wintypes.HWND
    user.FindWindowExW.argtypes = (wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    def its_window() -> int | None:
        window = None
        while window := user.FindWindowExW(None, window, ending.WINDOW_CLASS, None):
            owner = wintypes.DWORD()
            user.GetWindowThreadProcessId(window, ctypes.byref(owner))
            if owner.value == app.pid:
                return window
        return None

    assert until(lambda: its_window() is not None, 30)
    assert user.PostMessageW(its_window(), 0x16, 1, 0)  # WM_ENDSESSION: it is ending

    stopped_at_once(folder, app)


def test_the_tightest_drive_is_the_one_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = {tmp_path: 500, tmp_path / "data": 100}
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(
        run.shutil, "disk_usage", lambda folder: SimpleNamespace(free=free[Path(folder)])
    )

    found = run.tightest([tmp_path, tmp_path / "data" / "not made yet"])

    assert found is not None and found[0] == 100


def test_an_update_that_was_asked_for_and_refused_starts_the_app_again(folder: Path) -> None:
    (folder / "installed").touch()
    app = Running(folder)
    app.up()

    (folder / "updates").mkdir()
    request = {"package": str(folder / "new.nupkg"), "sha256": "a" * 64}
    (folder / "updates" / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (folder / "logs" / "stop.request").write_text("stop", encoding="utf-8")  # what the API does

    until(lambda: sum("is running at" in line for line in app.lines) == 2, 90)
    result = json.loads((folder / "updates" / "result.json").read_text(encoding="utf-8"))
    assert result["text"].startswith("Nothing was updated.")
    assert not (folder / "updates" / "request.json").exists()

    assert command(folder, "stop").returncode == 0
    app.ended()
    assert app.process.returncode == 0


def test_a_request_left_by_an_earlier_run_is_not_acted_on(folder: Path) -> None:
    (folder / "installed").touch()
    (folder / "updates").mkdir()
    (folder / "updates" / "request.json").write_text(
        json.dumps({"package": "x", "sha256": "a" * 64}), encoding="utf-8"
    )
    app = Running(folder)
    app.up()

    assert command(folder, "stop").returncode == 0
    app.ended()
    assert app.process.returncode == 0
    assert not (folder / "updates" / "result.json").exists()


@pytest.mark.parametrize("code", [0, 1])
def test_an_update_that_cannot_run_leaves_a_note_and_no_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int
) -> None:
    from app import paths, update_run

    monkeypatch.setattr(paths, "DATA_HOME", tmp_path)
    monkeypatch.setattr(run, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(run, "installed", lambda: True)
    starts: list[int] = []

    def started(*_: object, **__: object) -> int:
        starts.append(1)
        if len(starts) == 1:
            update_run.ask(tmp_path / "gone.nupkg", "a" * 64)
            return code
        return 0

    def vanished(*_: object) -> int:
        raise FileNotFoundError(2, "gone", "x")

    monkeypatch.setattr(run, "_start", started)
    monkeypatch.setattr(run, "update", vanished)

    assert run.start(window=False, show=lambda _: None) == code

    assert len(starts) == (2 if code == 0 else 1)  # started again after a refusal
    assert update_run.take_request() is None
    assert update_run.last_result() is not None


def test_a_restart_the_app_asks_for_starts_it_again(folder: Path) -> None:
    app = Running(folder)
    app.up()

    (folder / "logs" / "restart.request").write_text("restart", encoding="utf-8")
    until(lambda: sum("is running at" in line for line in app.lines) == 2, 60)
    assert not (folder / "logs" / "restart.request").exists()
    assert (folder / "steps").read_text().splitlines().count("local_services prepare") == 2

    assert command(folder, "stop").returncode == 0
    output = app.ended()
    assert app.process.returncode == 0 and output.count("is running at") == 2
