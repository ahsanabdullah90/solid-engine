"""Setup safety: free ports when one is busy (I3) and generated passwords on a new install (I7).

No real database is needed. The Redis tests start a throwaway server when ``redis-server`` is
installed and are skipped otherwise.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from app.config import Settings, settings
from app.services import local_runtime, local_setup

SHIPPED_URL = "postgresql+asyncpg://solid_user:solid_password@localhost:5432/solid_engine"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def listening(port: int) -> Iterator[None]:
    """Another program holding a port."""
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen()
        yield


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway install: its own .env, runtime and log folders."""
    for key in list(os.environ):
        if key.upper() in {"DATABASE_URL", "REDIS_URL", "API_PORT", "UI_PORT"}:
            monkeypatch.delenv(key)
    monkeypatch.setattr(local_setup, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(local_setup, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(settings, "data_dir", "")
    monkeypatch.setattr(settings, "database_url", SHIPPED_URL)
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6379/0")
    monkeypatch.setattr(settings, "api_port", 8000)
    monkeypatch.setattr(settings, "ui_port", 5173)
    (tmp_path / ".env").write_text(
        "# keep me\nANTHROPIC_API_KEY=sk-keep\n"
        f"DATABASE_URL={SHIPPED_URL}\nPOSTGRES_PASSWORD=solid_password\n"
        "REDIS_URL=redis://localhost:6379/0\n",
        encoding="utf-8",
    )
    return tmp_path


def env_values(root: Path) -> dict[str, str]:
    lines = (root / ".env").read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


class FakeDatabase:
    """Stands in for the PostgreSQL programs, so only the decisions are tested."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, found: str = "refused") -> None:
        self.created_with: list[str] = []
        self.started_on: list[int] = []
        self.probed = 0
        self.running = False
        self.found = found
        monkeypatch.setattr(local_runtime, "_create_cluster", self.create)
        monkeypatch.setattr(local_runtime, "_start_cluster", self.started_on.append)
        monkeypatch.setattr(local_runtime, "_ensure_database", self.ensure)
        monkeypatch.setattr(local_runtime, "_probe_postgres", self.probe)
        # Fetching and switching the database files is tested in test_postgres_files.py.
        monkeypatch.setattr(local_runtime, "_prepare_files", lambda: None)
        monkeypatch.setattr(local_runtime, "_switch_waits", lambda: False)
        monkeypatch.setattr(local_runtime, "_pg_ctl", lambda *_a: 0 if self.running else 3)

    def create(self) -> None:
        self.created_with.append(str(local_runtime.db_params()["password"]))
        self.make_cluster()

    @staticmethod
    def make_cluster() -> None:
        local_runtime.pgdata_dir().mkdir(parents=True, exist_ok=True)
        (local_runtime.pgdata_dir() / "PG_VERSION").write_text("16", encoding="utf-8")

    async def ensure(self) -> None:
        return None

    async def probe(self) -> str:
        self.probed += 1
        return self.found


def use_db_port(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    url = make_url(settings.database_url).set(port=port)
    monkeypatch.setattr(settings, "database_url", url.render_as_string(hide_password=False))


# ------------------------------------------------------------------ settings and .env
def test_ports_are_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_PORT", "8123")
    monkeypatch.setenv("UI_PORT", "5999")
    cfg = Settings(_env_file=None)
    assert (cfg.api_port, cfg.ui_port) == (8123, 5999)


# Run in a fresh Python so the app is built with the UI port the launcher chose.
ORIGIN_PROBE = """
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from app.main import app

client = TestClient(app, base_url="http://localhost")
for origin in ("http://localhost:5999", "http://127.0.0.1:5999", "http://localhost:3000",
               "http://localhost:5173", "http://localhost:4123", "http://localhost:8123"):
    reply = client.options(
        "/api/health",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
    )
    api = reply.headers.get("access-control-allow-origin") == origin
    try:
        with client.websocket_connect("ws://localhost/ws/events", headers={"origin": origin}) as ws:
            socket = ws.receive_json()["type"] == "CONNECTED"
    except WebSocketDisconnect:
        socket = False
    print("RESULT", origin, api, socket)
"""


def test_only_the_screens_ports_in_use_may_talk_to_the_api() -> None:
    done = subprocess.run(
        [sys.executable, "-c", ORIGIN_PROBE],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "UI_PORT": "5999", "API_PORT": "8123"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    results = {
        line.split()[1]: line.split()[2:]
        for line in done.stdout.splitlines()
        if line.startswith("RESULT")
    }
    assert results, done.stderr[-2000:]
    # 8123 is the API's own port: it serves the built screens. 5999 is Vite, for development.
    for origin in ("http://localhost:5999", "http://127.0.0.1:5999", "http://localhost:8123"):
        assert results[origin] == ["True", "True"]
    # Neither an old fixed entry nor whatever took the usual port is trusted.
    for origin in ("http://localhost:3000", "http://localhost:5173", "http://localhost:4123"):
        assert results[origin] == ["False", "False"]


def test_env_update_keeps_other_lines_and_leaves_no_temp_file(install: Path) -> None:
    local_setup.set_env_value(install / ".env", "DATABASE_URL", "x://y")
    text = (install / ".env").read_text(encoding="utf-8")
    assert "# keep me" in text and "ANTHROPIC_API_KEY=sk-keep" in text
    assert env_values(install)["DATABASE_URL"] == "x://y"
    assert [p.name for p in install.iterdir() if p.name.startswith(".env")] == [".env"]


# ------------------------------------------------------------------ ports
def test_a_busy_port_is_not_free_and_is_skipped() -> None:
    port = free_port()
    assert local_setup.port_is_free(port)
    with listening(port):
        assert not local_setup.port_is_free(port)
        assert local_setup.choose_port(port) > port
    assert local_setup.choose_port(port, taken={port}) > port


def test_app_ports_move_past_busy_ones(install: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = free_port()
    monkeypatch.setattr(settings, "api_port", api)
    monkeypatch.setattr(settings, "ui_port", api)  # even the same preference must not collide
    with listening(api):
        ports = local_setup.pick_app_ports(db_port=5432, redis_port=6379)
    assert ports["api_port"] != api
    assert ports["ui_port"] not in {api, ports["api_port"]}
    saved = json.loads((install / "logs" / "ports.json").read_text(encoding="utf-8"))
    assert saved == ports


def test_a_part_of_this_app_left_running_stops_the_start(install: Path) -> None:
    left = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", "app.watcher.daemon"],
        cwd=Path(__file__).resolve().parent,  # inside this app's folder
    )
    try:
        (install / "logs").mkdir()
        (install / "logs" / "pids.json").write_text(
            json.dumps([{"name": "watcher", "pid": left.pid}]), encoding="utf-8-sig"
        )
        with pytest.raises(local_setup.SetupError, match="StopSolidEngine"):
            local_setup.pick_app_ports(db_port=5432, redis_port=6379)
    finally:
        left.kill()
        left.wait()


# ------------------------------------------------------------------ PostgreSQL
def test_a_new_install_gets_its_own_passwords(
    install: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeDatabase(monkeypatch)
    port = free_port()
    use_db_port(monkeypatch, port)

    message = local_runtime.start_postgres()

    values = env_values(install)
    password = make_url(values["DATABASE_URL"]).password
    assert password and password != "solid_password" and len(password) >= 32
    assert fake.created_with == [password]
    assert values["POSTGRES_PASSWORD"] == password
    redis_password = make_url(values["REDIS_URL"]).password
    assert redis_password and redis_password != password
    assert make_url(settings.redis_url).password == redis_password
    assert values["ANTHROPIC_API_KEY"] == "sk-keep"
    shown = message + "".join(capsys.readouterr())
    assert password not in shown and redis_password not in shown


def test_an_existing_database_keeps_its_password(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch)
    fake.make_cluster()
    use_db_port(monkeypatch, free_port())
    before = (install / ".env").read_bytes()

    local_runtime.start_postgres()

    assert not fake.created_with and len(fake.started_on) == 1
    assert (install / ".env").read_bytes() == before
    assert make_url(settings.database_url).password == "solid_password"


def test_a_busy_database_port_moves_an_existing_database(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch, found="login")  # even a server that would let us in
    fake.make_cluster()
    port = free_port()
    use_db_port(monkeypatch, port)

    with listening(port):
        local_runtime.start_postgres()

    moved = make_url(env_values(install)["DATABASE_URL"])
    assert moved.port != port and moved.password == "solid_password"
    assert fake.started_on == [moved.port] and fake.probed == 0  # never touched the other one


@pytest.mark.parametrize("found", ["refused", "other-copy"])
def test_a_new_install_steps_around_someone_elses_database(
    install: Path, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    fake = FakeDatabase(monkeypatch, found=found)
    port = free_port()
    use_db_port(monkeypatch, port)

    with listening(port):
        local_runtime.start_postgres()

    moved = make_url(env_values(install)["DATABASE_URL"])
    assert moved.port != port and moved.password != "solid_password"
    assert fake.started_on == [moved.port]


def test_a_server_that_accepts_the_password_is_still_used(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch, found="login")
    port = free_port()
    use_db_port(monkeypatch, port)
    before = (install / ".env").read_bytes()

    with listening(port):
        local_runtime.start_postgres()

    assert not fake.created_with and not fake.started_on
    assert (install / ".env").read_bytes() == before


def test_a_refused_own_password_is_an_error_not_a_new_empty_database(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch, found="refused")
    port = free_port()
    monkeypatch.setattr(
        settings, "database_url", f"postgresql+asyncpg://me:s3cret@localhost:{port}/appdb"
    )

    with listening(port), pytest.raises(local_runtime.LocalRuntimeError) as error:
        local_runtime.start_postgres()

    assert not fake.created_with and "s3cret" not in str(error.value)


def test_a_first_run_that_failed_half_way_can_still_move(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch)
    port = free_port()
    use_db_port(monkeypatch, port)

    def broken() -> None:
        raise local_runtime.LocalRuntimeError("disk full")

    monkeypatch.setattr(local_runtime, "_create_cluster", broken)
    with pytest.raises(local_runtime.LocalRuntimeError):
        local_runtime.start_postgres()
    password = make_url(env_values(install)["DATABASE_URL"]).password

    monkeypatch.setattr(local_runtime, "_create_cluster", fake.create)
    with listening(port):
        local_runtime.start_postgres()

    assert fake.created_with == [password]
    assert make_url(env_values(install)["DATABASE_URL"]).port != port


def test_the_running_database_port_is_remembered(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch)
    fake.make_cluster()
    fake.running = True
    (local_runtime.pgdata_dir() / "postmaster.pid").write_text(
        "123\n/somewhere\n1700000000\n5477\n\nlocalhost\n", encoding="utf-8"
    )

    local_runtime.start_postgres()

    assert make_url(env_values(install)["DATABASE_URL"]).port == 5477


def test_an_address_from_the_environment_is_never_rewritten(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch)
    fake.make_cluster()
    port = free_port()
    use_db_port(monkeypatch, port)
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    before = (install / ".env").read_bytes()

    with listening(port), pytest.raises(local_runtime.LocalRuntimeError, match="environment"):
        local_runtime.start_postgres()

    assert (install / ".env").read_bytes() == before and not fake.started_on


def test_a_database_on_another_computer_is_left_alone(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch)
    monkeypatch.setattr(
        settings, "database_url", "postgresql+asyncpg://me:s3cret@db.example:5432/appdb"
    )

    local_runtime.start_postgres()

    assert not fake.created_with and not fake.started_on


def test_a_missing_data_drive_is_not_taken_for_a_new_install(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database is on a drive that is not connected: a new password would lock it out."""
    fake = FakeDatabase(monkeypatch)
    monkeypatch.setattr(settings, "data_dir", str(install / "not-connected" / "db"))
    port = free_port()
    use_db_port(monkeypatch, port)
    before = (install / ".env").read_bytes()

    with pytest.raises(local_runtime.LocalRuntimeError, match="connected"):
        local_runtime.start_postgres()
    with listening(port), pytest.raises(local_runtime.LocalRuntimeError, match="connected"):
        local_runtime.start_postgres()

    assert (install / ".env").read_bytes() == before
    assert not fake.created_with and not fake.started_on
    assert not (install / "not-connected").exists()


@pytest.mark.parametrize("data_dir", ["", "empty-drive"])
def test_a_database_that_ran_here_and_is_gone_is_not_replaced(
    install: Path, monkeypatch: pytest.MonkeyPatch, data_dir: str
) -> None:
    fake = FakeDatabase(monkeypatch)
    if data_dir:  # the folder is there (an unmounted drive's mount point) but holds no database
        (install / data_dir).mkdir()
        monkeypatch.setattr(settings, "data_dir", str(install / data_dir))
    log = local_runtime.RUNTIME_DIR / "logs" / "postgres.log"
    log.parent.mkdir(parents=True)
    log.write_text("LOG:  database system is ready to accept connections\n", encoding="utf-8")
    use_db_port(monkeypatch, free_port())
    before = (install / ".env").read_bytes()

    with pytest.raises(local_runtime.LocalRuntimeError, match=r"postgres\.log"):
        local_runtime.start_postgres()

    assert (install / ".env").read_bytes() == before
    assert not fake.created_with and not fake.started_on


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no owner-only file mode.")
def test_files_with_passwords_are_readable_only_by_their_owner(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: dict[str, int] = {}
    real_replace = os.replace

    def watching(source: Path, target: Path) -> None:
        modes["temp"] = Path(source).stat().st_mode & 0o777
        real_replace(source, target)

    def initdb(command: list[str]) -> tuple[int, str]:
        pwfile = next(a for a in command if a.startswith("--pwfile=")).split("=", 1)[1]
        modes["pwfile"] = Path(pwfile).stat().st_mode & 0o777
        made = Path(command[command.index("-D") + 1])
        made.mkdir()
        (made / "PG_VERSION").write_text("16", encoding="utf-8")
        return 0, ""

    create = local_runtime._create_cluster
    FakeDatabase(monkeypatch)
    monkeypatch.setattr(local_runtime, "_create_cluster", create)  # the real one
    monkeypatch.setattr(local_runtime, "pg_binary", lambda name: name)
    monkeypatch.setattr(local_runtime, "_run_initdb", initdb)
    monkeypatch.setattr(local_setup.os, "replace", watching)
    (install / ".env").chmod(0o644)
    (install / ".env.tmp").write_text("left by an interrupted run", encoding="utf-8")
    (install / ".env.tmp").chmod(0o644)
    use_db_port(monkeypatch, free_port())

    old = os.umask(0o022)
    try:
        local_runtime.start_postgres()
    finally:
        os.umask(old)

    assert modes == {"temp": 0o600, "pwfile": 0o600}
    assert (install / ".env").stat().st_mode & 0o777 == 0o600


# ------------------------------------------------------------------ Redis
needs_redis = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("redis-server") is None,
    reason="Needs redis-server (Linux or macOS).",
)


@pytest.fixture
def redis_install(install: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    port = free_port()
    monkeypatch.setattr(settings, "redis_url", f"redis://:s3cret-redis@localhost:{port}/0")
    yield install
    local_runtime.stop_redis()


@needs_redis
def test_redis_takes_its_password_from_a_file_not_the_command_line(redis_install: Path) -> None:
    import psutil
    import redis

    message = local_runtime.start_redis()

    client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    assert client.ping()
    pid = int(client.info("server")["process_id"])
    assert "s3cret-redis" not in " ".join(psutil.Process(pid).cmdline())
    assert "s3cret-redis" not in message
    log = local_runtime.RUNTIME_DIR / "logs" / "redis.log"
    assert "s3cret-redis" not in log.read_text(encoding="utf-8", errors="replace")
    assert not list(local_runtime.data_root().rglob("redis.conf"))
    with pytest.raises(redis.AuthenticationError):
        redis.Redis(port=make_url(settings.redis_url).port).ping()
    client.close()


@needs_redis
def test_another_programs_redis_is_stepped_around_and_left_running(
    redis_install: Path, tmp_path: Path
) -> None:
    import redis

    port = make_url(settings.redis_url).port
    other = subprocess.Popen(
        [shutil.which("redis-server"), "--port", str(port), "--save", ""],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
    )
    try:
        assert local_runtime._wait_for_port(port, 10)
        local_runtime.start_redis()
        moved = make_url(env_values(redis_install)["REDIS_URL"])
        assert moved.port != port and moved.password == "s3cret-redis"
        local_runtime.stop_redis()
        assert redis.Redis(port=port).ping()  # theirs is still up
    finally:
        other.kill()
        other.wait()


@needs_redis
def test_another_copys_redis_is_not_shared_or_stopped(
    redis_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import redis

    local_runtime.start_redis()
    first_url = settings.redis_url
    first_runtime = local_runtime.RUNTIME_DIR

    # A second copy of the app, set to the same port and even the same password.
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", redis_install / "second")
    local_runtime.start_redis()
    assert make_url(settings.redis_url).port != make_url(first_url).port
    local_runtime.stop_redis()
    monkeypatch.setattr(settings, "redis_url", first_url)
    assert "left it alone" in local_runtime.stop_redis()
    assert redis.Redis.from_url(first_url).ping()
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", first_runtime)


@pytest.mark.skipif(sys.platform != "win32", reason="The redis-windows build.")
def test_the_windows_redis_reads_its_password_file(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import redis

    # Use this copy's own download. Only CI may fetch it: a test never downloads to a PC.
    real_runtime = Path(local_setup.__file__).resolve().parents[3] / ".solid_runtime"
    have = sorted((real_runtime / "redis").rglob("redis-server.exe"))
    if have:
        monkeypatch.setattr(local_runtime, "redis_server_path", lambda: str(have[0]))
    elif not os.environ.get("CI"):
        pytest.skip("Start the app once to fetch Redis.")
    port = free_port()
    monkeypatch.setattr(settings, "redis_url", f"redis://:s3cret-redis@localhost:{port}/0")

    try:
        assert local_runtime.start_redis() == f"Redis ready on port {port}."
        with pytest.raises(redis.AuthenticationError):
            redis.Redis(port=port).ping()
        assert redis.Redis.from_url(settings.redis_url).ping()
        # Ours is gone; the download ships a redis.conf of its own in another folder.
        assert not (local_runtime.data_root() / "redis-data" / "redis.conf").exists()
    finally:
        stopped = local_runtime.stop_redis()
    assert stopped == "Redis stopped."


def test_the_screen_start_command_does_not_fix_a_port() -> None:
    """A port in the npm script would override the one the launcher chose."""
    package = json.loads(
        (local_setup.REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8")
    )
    assert [c for c in package["scripts"].values() if "--port" in c] == []


@pytest.mark.parametrize("script", ["start.ps1", "stop.ps1", "create-shortcut.ps1"])
def test_windows_scripts_parse(script: str) -> None:
    """Catches a syntax error in a launcher before a double-click does (CI has PowerShell)."""
    shell = shutil.which("powershell") or shutil.which("pwsh")  # 5.1 first: the .bat uses it
    if not shell:
        pytest.skip("PowerShell is not installed here")
    command = (
        "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
        "$env:SCRIPT_TO_PARSE, [ref]$null, [ref]$e); "
        "$e | ForEach-Object { $_.Extent.StartLineNumber.ToString() + ': ' + $_.Message }"
    )
    proc = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "SCRIPT_TO_PARSE": str(local_setup.REPO_ROOT / script)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert proc.stdout.strip() == ""


# ------------------------------------------------------------------ for the supervisor
def test_the_supervisor_is_told_to_start_a_database_left_running(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDatabase(monkeypatch)
    fake.make_cluster()
    fake.running = True
    asked: list[tuple[str, ...]] = []

    def pg_ctl(*args: str) -> int:
        asked.append(args)
        if args[0] == "stop":
            fake.running = False
        return 0 if fake.running or args[0] == "stop" else 3

    monkeypatch.setattr(local_runtime, "_pg_ctl", pg_ctl)
    monkeypatch.setattr(local_runtime, "pg_binary", lambda name: str(install / "bin" / name))
    monkeypatch.setattr(local_runtime, "download_redis", lambda: "redis-server")
    use_db_port(monkeypatch, free_port())
    monkeypatch.setattr(settings, "redis_url", f"redis://:s3cret@localhost:{free_port()}/0")

    plan = local_runtime.prepare_for_supervisor()

    assert ("stop", "-m", "fast", "-w") in asked and not fake.started_on
    assert plan["database"]["port"] == local_runtime.db_params()["port"]
    assert plan["database"]["data"] == str(local_runtime.pgdata_dir())
    assert plan["database"]["binaries"] == str(install / "bin")
    assert plan["redis"]["password"] == "s3cret"
    assert plan["redis"]["server"] == "redis-server"


def test_the_supervisor_leaves_a_server_that_is_not_ours(
    install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeDatabase(monkeypatch, found="login")
    port = free_port()
    use_db_port(monkeypatch, port)
    monkeypatch.setattr(settings, "redis_url", "redis://far.example:6379/0")

    with listening(port):
        plan = local_runtime.prepare_for_supervisor()

    assert plan == {"database": None, "redis": None}


async def nothing_to_add() -> None:
    return None


@needs_redis
def test_the_supervisor_starts_the_redis_it_was_told_to(
    redis_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import redis

    from app.supervisor import run

    local_runtime.start_redis()  # left running by an earlier start
    monkeypatch.setattr(local_runtime, "_ready_postgres", lambda **_kw: "their database")
    monkeypatch.setattr(local_runtime, "_ensure_database", nothing_to_add)

    plan = local_runtime.prepare_for_supervisor()

    port = make_url(settings.redis_url).port
    assert not local_runtime.port_open(port)  # stopped, to be started again as the supervisor's
    part = run.build({**plan, "api_port": free_port(), "move_unfinished": True}, sys.executable)[0]
    part.start()
    try:
        assert local_runtime._wait_for_port(port, 10)
        monkeypatch.setitem(os.environ, "REDIS_URL", settings.redis_url)
        local_runtime.finish_start()
        client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
        assert client.get(local_runtime.REDIS_OWNER_KEY) == local_runtime.instance_id()
        assert client.config_get("appendonly")["appendonly"] == "yes"
        client.close()
    finally:
        part.kill()


def test_what_the_supervisor_is_handed_comes_on_one_line(
    install: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import local_services

    monkeypatch.setattr(
        local_runtime, "prepare_for_supervisor", lambda: {"database": None, "redis": None}
    )
    monkeypatch.setattr(local_setup, "pick_app_ports", lambda **_kw: {"api_port": 1, "ui_port": 2})

    assert local_services.main(["prepare"]) == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert json.loads(last.removeprefix("SOLID_PLAN ")) == {
        "database": None,
        "redis": None,
        "api_port": 1,
        "ui_port": 2,
        "move_unfinished": False,
    }


def test_a_first_start_with_an_empty_data_folder_needs_no_settings_file(
    install: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An installed app: nothing has copied .env.example to the data folder."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import local_services

    (install / ".env").unlink()
    fake = FakeDatabase(monkeypatch)
    for key in ("database_url", "redis_url"):
        monkeypatch.setattr(settings, key, Settings.model_fields[key].default)
    use_db_port(monkeypatch, free_port())
    monkeypatch.setattr(local_runtime, "pg_binary", lambda name: str(install / "bin" / name))
    monkeypatch.setattr(local_runtime, "download_redis", lambda: "redis-server")
    monkeypatch.setattr(local_runtime.local_setup, "port_is_free", lambda _port: True)

    assert local_services.main(["prepare"]) == 0

    *said, last = capsys.readouterr().out.splitlines()
    plan = json.loads(last.removeprefix("SOLID_PLAN "))
    saved = env_values(install)
    password = make_url(saved["DATABASE_URL"]).password
    assert password != "solid_password" and fake.created_with == [password]
    assert plan["redis"]["password"] == make_url(saved["REDIS_URL"]).password != ""
    assert plan["database"] and plan["api_port"] and (install / "logs" / "ports.json").is_file()
    assert password not in "".join(said)
