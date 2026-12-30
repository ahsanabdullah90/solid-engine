"""The supervisor with real programs: one at a time, and none left behind.

The tests with the real database and Redis run where their programs are installed. CI sets
``SUPERVISOR_SERVERS=required`` so that they cannot be skipped there by mistake.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import venv
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import supervised_app

from app import paths
from app.supervisor import core, lock, parts, process, servers

BACKEND = Path(__file__).resolve().parents[1]
PASSWORD = 'pa ss "quoted" \\ word'
# Takes no notice of being asked to stop.
DEAF = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)"
OBEDIENT = "import sys; sys.stdin.read()"


def until(true: Callable[[], Any], seconds: float = 60) -> bool:
    deadline = time.monotonic() + seconds
    while not true():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def running(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)  # ask only for its state
        if not handle:
            return False
        code = wintypes.DWORD()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        # "Z": it has ended and only waits for its parent to take note.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):  # gone, also between opening and reading
        if Path("/proc").is_dir():
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def supervisor(wanted: dict[str, Any]) -> subprocess.Popen[str]:
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    return subprocess.Popen(
        [sys.executable, str(BACKEND / "tests" / "supervised_app.py"), json.dumps(wanted)],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )


def started(app: subprocess.Popen[str]) -> dict[str, int]:
    assert app.stdout
    line = app.stdout.readline()
    assert line, f"the supervisor ended with code {app.wait(30)}"
    return json.loads(line)


@pytest.fixture
def apps() -> Iterator[list[subprocess.Popen[str]]]:
    ours: list[subprocess.Popen[str]] = []
    yield ours
    for app in ours:
        app.kill()
        app.wait(30)


def _missing(what: str) -> None:
    if os.environ.get("SUPERVISOR_SERVERS") == "required":
        pytest.fail(f"{what}, and this run must test with the real servers")
    pytest.skip(what)


@pytest.fixture
def plain_folder() -> Iterator[Path]:
    """A folder with the usual rights. pytest's own are for the owner and administrators, and
    on Windows the database runs without administrator rights."""
    folder = Path(tempfile.gettempdir()) / f"solid-supervisor-{uuid.uuid4().hex}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)  # made above, for this test alone


@pytest.fixture
def database_settings(plain_folder: Path) -> dict[str, Any]:
    name = "pg_ctl.exe" if sys.platform == "win32" else "pg_ctl"
    on_path = shutil.which("pg_ctl")
    folders = [
        os.environ.get("PGBIN"),
        *sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True),
        Path(on_path).parent if on_path else None,
    ]
    binaries = next((Path(f) for f in folders if f and (Path(f) / name).is_file()), None)
    if binaries is None:
        _missing("PostgreSQL's programs are not installed")
    assert binaries
    if sys.platform != "win32" and os.geteuid() == 0:
        _missing("PostgreSQL does not run as root")
    data = plain_folder / "database"
    initdb = str(binaries / name.replace("pg_ctl", "initdb"))
    made = subprocess.run(
        [initdb, "-D", str(data), "-U", "solid", "--auth=trust", "-E", "UTF8"],
        check=False,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=180,
    )
    assert made.returncode == 0, made.stderr
    # No Unix socket: its usual folder belongs to the system's own server.
    options = [] if sys.platform == "win32" else ["-c", "unix_socket_directories="]
    return {"binaries": str(binaries), "data": str(data), "port": free_port(), "options": options}


@pytest.fixture
def redis_settings(tmp_path: Path) -> dict[str, Any]:
    bundled = sorted((paths.RUNTIME_DIR / "redis").rglob("redis-server.exe"))
    server = str(bundled[0]) if bundled else shutil.which("redis-server")
    if server is None:
        _missing("redis-server is not installed")
    options = ["--appendonly", "yes", "--save", ""]
    return {
        "server": server,
        "data": str(tmp_path / "redis"),
        "port": free_port(),
        "password": PASSWORD,
        "options": options,
    }


# ------------------------------------------------------------------ one at a time
def test_the_lock_is_held_by_one_at_a_time(tmp_path: Path) -> None:
    first, second = (lock.InstanceLock(tmp_path / "new" / "supervisor.lock") for _ in range(2))
    assert first.acquire() and first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()
    assert lock.app_lock().path == paths.RUNTIME_DIR / "supervisor.lock"


def test_a_second_supervisor_is_refused_until_the_first_is_gone(
    tmp_path: Path, apps: list[subprocess.Popen[str]]
) -> None:
    apps.append(supervisor({"folder": str(tmp_path)}))
    started(apps[0])
    apps.append(supervisor({"folder": str(tmp_path)}))
    assert apps[1].wait(60) == 3
    apps[0].kill()
    apps[0].wait(30)
    apps.append(supervisor({"folder": str(tmp_path)}))
    started(apps[2])


# ------------------------------------------------------------------ none left behind
def test_no_program_is_left_when_the_supervisor_is_killed(
    tmp_path: Path, apps: list[subprocess.Popen[str]]
) -> None:
    apps.append(supervisor({"folder": str(tmp_path), "starts": "own"}))
    pids = started(apps[0])
    assert all(running(pid) for pid in pids.values())

    try:
        apps[0].kill()  # no chance to clean up
        apps[0].wait(30)

        assert until(lambda: not running(pids["stand-in"]))
        if sys.platform == "win32":  # the job reaches what a part started, too
            assert until(lambda: not running(pids["its own"]))
        assert running(pids["outlives"])  # as Ollama must
    finally:  # end the test's own programs that are left, by their numbers
        for name in ("its own", "outlives"):
            if running(pids[name]):
                os.kill(pids[name], 9)


def test_the_database_and_redis_go_with_a_killed_supervisor_and_come_back(
    tmp_path: Path,
    apps: list[subprocess.Popen[str]],
    database_settings: dict[str, Any],
    redis_settings: dict[str, Any],
) -> None:
    wanted = {"folder": str(tmp_path), "database": database_settings, "redis": redis_settings}
    record = Path(database_settings["data"]) / "postmaster.pid"
    ports = (database_settings["port"], redis_settings["port"])

    for _ in range(2):  # the second start finds the data as the first kill left it
        apps.append(supervisor(wanted))
        started(apps[-1])
        database_pid = int(record.read_text(encoding="utf-8").split()[0])
        assert running(database_pid) and all(listening(port) for port in ports)

        apps[-1].kill()
        apps[-1].wait(30)

        assert until(lambda pid=database_pid: not running(pid))
        assert until(lambda: not any(listening(port) for port in ports))
        if sys.platform == "linux":
            assert until(lambda: not record.exists())  # it shut down, it was not cut off


@pytest.mark.skipif(sys.platform != "win32", reason="the job is Windows's")
def test_the_job_also_holds_what_a_virtual_environment_starts(
    tmp_path: Path, apps: list[subprocess.Popen[str]]
) -> None:
    """The app runs from one, whose python.exe is a step with a job of its own in between."""
    venv.create(tmp_path / "venv")
    python = str(tmp_path / "venv" / "Scripts" / "python.exe")
    apps.append(supervisor({"folder": str(tmp_path), "starts": "plain", "python": python}))
    pids = started(apps[0])
    assert running(pids["its own"])

    apps[0].kill()
    apps[0].wait(30)

    try:
        assert until(lambda: not running(pids["stand-in"]))
        assert until(lambda: not running(pids["its own"]))
    finally:
        if running(pids["its own"]):
            os.kill(pids["its own"], 9)


# ------------------------------------------------------------------ one program
def program(tmp_path: Path, code: str, **kwargs: Any) -> process.Program:
    return process.Program(
        "worker",
        [sys.executable, "-c", code],
        log=tmp_path / "program.log",
        healthy=lambda: True,
        **kwargs,
    )


def test_the_end_of_its_input_asks_a_part_to_stop(tmp_path: Path) -> None:
    part = program(tmp_path, OBEDIENT)
    part.start()
    assert part.exit_code() is None
    part.ask_to_stop()
    assert until(lambda: part.exit_code() == 0)
    part.kill()  # nothing left to do
    part.start()
    part.kill()
    assert part.exit_code() is not None


def test_a_program_that_will_not_close_never_gets_a_second_one_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process, "GONE_WITHIN", 0.5)
    part = program(tmp_path, DEAF, kill=lambda running_process: None)  # closing it fails
    part.start()
    pid = part.pid
    assert pid
    try:
        part.ask_to_stop()
        assert part.exit_code() is None
        with pytest.raises(OSError, match="still running"):
            part.kill()
        with pytest.raises(OSError, match="still running"):
            part.start()

        # The supervisor plans a restart although closing it failed: the start refuses.
        clock = SimpleClock()
        said: list[str] = []
        supervisor_ = core.Supervisor([part], say=said.append, clock=clock)
        watched = supervisor_._watched[0]
        watched.started = watched.answered = True
        part._healthy = lambda: False
        for _ in range(400):
            clock.time += core.CHECK_EVERY
            supervisor_.tick()
        assert part.pid == pid
        assert any("could not be closed" in line for line in said)
        assert any("could not be started" in line for line in said)
    finally:
        process.close_the_tree(part._process)  # type: ignore[arg-type]
        assert until(lambda: not running(pid))


class SimpleClock:
    def __init__(self) -> None:
        self.time = 0.0

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds


def test_closing_a_part_by_force_leaves_ollama_running(tmp_path: Path) -> None:
    out = tmp_path / "stand-in.log"
    part = process.Program(
        "api",
        [sys.executable, "-c", supervised_app.STAND_IN, "own"],
        log=out,
        cwd=BACKEND,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
        healthy=lambda: bool(out.read_text().strip()),
    )
    part.start()
    pids: list[int] = []
    try:
        assert until(part.healthy)
        pids = [int(number) for number in out.read_text().split()[-2:]]
        own, outlives = pids
        assert running(own) and running(outlives)

        part.kill()  # with everything it started

        assert until(lambda: not running(own))
        assert running(outlives)
    finally:
        part.kill()
        for pid in pids:
            if running(pid):
                os.kill(pid, 9)


# ------------------------------------------------------------------ the servers
def check_server(part: Any, port: int) -> None:
    def answers() -> bool:
        try:
            return part.healthy()
        except OSError:
            return False

    for stop in (part.ask_to_stop, part.kill):
        part.start()
        assert until(answers)
        with pytest.raises(OSError, match="still running"):
            part.start()
        stop()
        assert until(lambda: part.exit_code() is not None)
        assert not listening(port)


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("pg_ctl", 30), OSError("no")])
def test_a_database_that_cannot_be_asked_is_taken_to_be_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fails(*command: str, timeout: float) -> int:
        raise error

    monkeypatch.setattr(servers, "_run", fails)
    part = servers.WindowsDatabase(tmp_path, tmp_path, 1, log=tmp_path / "postgres.log")
    assert part.exit_code() is None


def test_redis_takes_the_password_and_a_shutdown_over_the_network(
    tmp_path: Path, redis_settings: dict[str, Any]
) -> None:
    """The way it is stopped on Windows, tried on every system."""
    settings = {**redis_settings, "data": Path(redis_settings["data"])}
    part = servers.redis(log=tmp_path / "redis.log", **settings)
    port = settings["port"]
    part.start()
    try:
        assert until(lambda: listening(port))
        assert servers.redis_says(port, PASSWORD, "PING") == "+PONG"
        with pytest.raises(OSError, match="password"):
            servers.redis_says(port, "another", "PING")
        assert servers.redis_says(port, PASSWORD, "SHUTDOWN") == ""
        assert until(lambda: part.exit_code() == 0)
    finally:
        part.kill()


def test_redis_starts_answers_and_stops(tmp_path: Path, redis_settings: dict[str, Any]) -> None:
    settings = {**redis_settings, "data": Path(redis_settings["data"])}
    part = servers.redis(log=tmp_path / "redis.log", **settings)
    check_server(part, settings["port"])
    assert PASSWORD not in (tmp_path / "redis.log").read_text(encoding="utf-8", errors="replace")


def test_the_database_starts_answers_and_stops(database_settings: dict[str, Any]) -> None:
    settings = {
        **database_settings,
        "binaries": Path(database_settings["binaries"]),
        "data": Path(database_settings["data"]),
    }
    part = servers.database(log=settings["data"].parent / "postgres.log", **settings)
    check_server(part, settings["port"])


# ------------------------------------------------------------------ the app's own parts
@pytest.fixture
def part_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database_settings: dict[str, Any],
    redis_settings: dict[str, Any],
) -> Iterator[None]:
    """A database and Redis of their own for a part of the app, named in the environment."""
    password = "parts-test"
    settings = {
        **database_settings,
        "binaries": Path(database_settings["binaries"]),
        "data": Path(database_settings["data"]),
    }
    database = servers.database(log=settings["data"].parent / "postgres.log", **settings)
    redis_data = {**redis_settings, "data": Path(redis_settings["data"]), "password": password}
    redis = servers.redis(log=tmp_path / "redis.log", **redis_data)
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql+asyncpg://solid:x@localhost:{settings['port']}/postgres",
    )
    monkeypatch.setenv("REDIS_URL", f"redis://:{password}@127.0.0.1:{redis_data['port']}/0")
    monkeypatch.setenv("ENABLE_LOCAL_GPU", "false")
    try:
        for server in (database, redis):
            server.start()
            assert until(lambda server=server: answers(server), 120)
        yield
    finally:
        for server in (redis, database):
            server.kill()


def answers(part: Any) -> bool:
    try:
        return part.healthy()
    except OSError:
        return False


@pytest.mark.parametrize("name", ["worker", "watcher"])
def test_a_part_of_the_app_reports_in_and_leaves_when_asked(
    tmp_path: Path, part_environment: None, name: str
) -> None:
    log = tmp_path / f"{name}.log"
    part = getattr(parts, name)(sys.executable, log=log)
    part.start()
    try:
        assert until(part.healthy, 120), log.read_text(errors="replace")
        assert part.exit_code() is None and part.finishing() is None

        part.ask_to_stop()

        assert until(lambda: part.exit_code() is not None, 60), log.read_text(errors="replace")
        assert part.exit_code() == 0, log.read_text(errors="replace")
    finally:
        part.kill()


needs_db = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1", reason="set RUN_DB_TESTS=1 and DATABASE_URL to run"
)


@needs_db
def test_the_api_part_answers_and_leaves_when_asked(
    tmp_path: Path, redis_settings: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the run's own database, which has the search extension the app's tables need."""
    settings = {**redis_settings, "data": Path(redis_settings["data"]), "password": ""}
    redis = servers.redis(log=tmp_path / "redis.log", **settings)
    monkeypatch.setenv("REDIS_URL", f"redis://127.0.0.1:{settings['port']}/0")
    monkeypatch.setenv("ENABLE_LOCAL_GPU", "false")
    log = tmp_path / "api.log"
    api = parts.api(sys.executable, free_port(), log=log)
    try:
        redis.start()
        assert until(lambda: answers(redis))
        api.start()
        assert until(lambda: answers(api), 120), log.read_text(errors="replace")

        api.ask_to_stop()

        assert until(lambda: api.exit_code() is not None, 60), log.read_text(errors="replace")
        assert api.exit_code() == 0, log.read_text(errors="replace")
    finally:
        api.kill()
        redis.kill()
