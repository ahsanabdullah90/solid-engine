"""Run PostgreSQL (+pgvector) and Redis directly on the computer, without Docker.

PostgreSQL binaries come from the ``pgserver`` package (optional ``local`` extra); on Windows,
Redis is a pinned, hash-checked build from redis-windows. Everything lives in
``<project>/.solid_runtime/`` and listens on this computer only. Connection details come from
``DATABASE_URL`` / ``REDIS_URL``, so the app is configured the same way as with Docker.

A port held by another program does not stop the app: its own database or Redis moves to the next
free port and ``.env`` is updated. A new database gets generated passwords; an existing one keeps
its password.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import settings
from app.services import local_setup

IS_WINDOWS = sys.platform == "win32"
RUNTIME_DIR = Path(__file__).resolve().parents[3] / ".solid_runtime"

# Marks the Redis we started, so `stop` never shuts down somebody else's server.
REDIS_DBFILE = "solid-engine.rdb"
REDIS_VERSION = "7.4.11"
REDIS_ARCHIVE = f"Redis-{REDIS_VERSION}-Windows-x64-msys2.zip"
REDIS_URL = f"https://github.com/redis-windows/redis-windows/releases/download/{REDIS_VERSION}/{REDIS_ARCHIVE}"
REDIS_SHA256 = "ec629971d76756dd040204297f1a92f43848e7a5f4862d39426beeafcca2a2a9"

# Says which copy of the app a running Redis belongs to.
REDIS_OWNER_KEY = "solid-engine:owner"
# Left in the runtime folder when the app chose the database password itself.
GENERATED_MARKER = "generated-password"
SHIPPED_DB_PASSWORD = "solid_password"  # the placeholder in .env.example
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


class LocalRuntimeError(RuntimeError):
    """A local service could not be set up or started."""


def data_root() -> Path:
    """Where the database and Redis data live: DATA_DIR when set (outside the app folder), else .solid_runtime."""
    if settings.data_dir.strip():
        return Path(settings.data_dir).expanduser().resolve()
    return RUNTIME_DIR


def pgdata_dir() -> Path:
    return data_root() / "pgdata"


def uses_local_database() -> bool:
    """True once the Docker-free database has been created for this project."""
    return (pgdata_dir() / "PG_VERSION").exists()


def pg_binary(name: str) -> str | None:
    """Path to a PostgreSQL program shipped in ``pgserver``, without importing the package."""
    spec = importlib.util.find_spec("pgserver")
    if spec is None or not spec.submodule_search_locations:
        return None
    exe = Path(spec.submodule_search_locations[0]) / "pginstall" / "bin"
    exe = exe / (f"{name}.exe" if IS_WINDOWS else name)
    return str(exe) if exe.exists() else None


def db_params() -> dict[str, str | int]:
    url = make_url(settings.database_url)
    return {
        "host": url.host or "localhost",
        "port": url.port or 5432,
        "user": url.username or settings.postgres_user,
        "password": url.password or "",
        "database": url.database or settings.postgres_db,
    }


def redis_port() -> int:
    return make_url(settings.redis_url).port or 6379


def pg_dump_command(
    user: str, dbname: str, container: str = ""
) -> tuple[list[str], dict[str, str] | None] | None:
    """Command (and environment) that writes a custom-format dump to stdout, or None."""
    _ = container
    binary = pg_binary("pg_dump") or shutil.which("pg_dump")
    if binary is None:
        return None
    p = db_params()
    cmd = [binary, "-h", str(p["host"]), "-p", str(p["port"]), "-U", user, "-d", dbname]
    return [*cmd, "--format=custom"], {**os.environ, "PGPASSWORD": str(p["password"])}


RESTORE_CHECK_PREFIX = "restore_check_"


def _pg_client(name: str, *args: str) -> subprocess.CompletedProcess:
    """Run a PostgreSQL client program against this app's database server (options given by the caller)."""
    binary = pg_binary(name) or shutil.which(name)
    if binary is None:
        raise LocalRuntimeError(f"{name} is not available. Install the local database extra.")
    p = db_params()
    cmd = [binary, "-h", str(p["host"]), "-p", str(p["port"]), "-U", str(p["user"]), *args]
    env = {**os.environ, "PGPASSWORD": str(p["password"])}
    return subprocess.run(cmd, check=False, capture_output=True, timeout=600, env=env)


def restore_dump_to_check_database(dump: Path, check_db: str) -> str:
    """Restore a dump into a NEW throwaway database, prove it reads back, then drop that copy.

    The live database is never touched: the name must start with RESTORE_CHECK_PREFIX and differ from
    the live one. Returns a plain-language result.
    """
    live = str(db_params()["database"])
    if not check_db.startswith(RESTORE_CHECK_PREFIX) or check_db == live:
        raise LocalRuntimeError(
            f"A restore check uses a name starting with '{RESTORE_CHECK_PREFIX}'."
        )
    created = _pg_client("createdb", check_db)
    if created.returncode != 0:
        raise LocalRuntimeError(
            created.stderr.decode("utf-8", "replace").strip() or "createdb failed"
        )
    try:
        restored = _pg_client(
            "pg_restore",
            "--no-owner",
            "--no-privileges",
            "--exit-on-error",
            "-d",
            check_db,
            str(dump),
        )
        if restored.returncode != 0:
            raise LocalRuntimeError(
                restored.stderr.decode("utf-8", "replace").strip() or "pg_restore failed"
            )
        probe = _pg_client(
            "psql",
            "-d",
            check_db,
            "-tAc",
            "select count(*) from information_schema.tables where table_schema='public'",
        )
        count = probe.stdout.decode("utf-8", "replace").strip()
        if probe.returncode != 0 or not count.isdigit() or int(count) == 0:
            raise LocalRuntimeError("The restored copy has no tables.")
        return f"Restore check passed: {count} tables read back. Live database untouched."
    finally:
        _pg_client("dropdb", "--if-exists", check_db)


def pg_restore_list_command(container: str = "") -> list[str] | None:
    """Command that reads a dump from stdin and prints its table of contents, or None."""
    _ = container
    binary = pg_binary("pg_restore") or shutil.which("pg_restore")
    return [binary, "--list"] if binary else None


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex((host, port)) == 0


def _wait_for_port(port: int, seconds: int = 60) -> bool:
    for _ in range(seconds * 2):
        if port_open(port):
            return True
        time.sleep(0.5)
    return False


# ------------------------------------------------------------------ PostgreSQL
def _pg_ctl(*args: str) -> int:
    binary = pg_binary("pg_ctl")
    if binary is None:
        raise LocalRuntimeError('PostgreSQL package missing: pip install -e ".[local]"')
    # No pipes: the server process would inherit them and this call would never return.
    return subprocess.run(
        [binary, "-D", str(pgdata_dir()), *args],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
        timeout=180,
    ).returncode


def _create_cluster() -> None:
    initdb = pg_binary("initdb")
    if initdb is None:
        raise LocalRuntimeError('PostgreSQL package missing: pip install -e ".[local]"')
    p = db_params()
    if not p["password"]:
        raise LocalRuntimeError("DATABASE_URL needs a password to create the local database.")
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    data_root().mkdir(parents=True, exist_ok=True)
    pwfile = RUNTIME_DIR / "initdb.pw"
    local_setup.write_private(pwfile, str(p["password"]))
    try:
        proc = subprocess.run(
            [
                initdb,
                "-D",
                str(pgdata_dir()),
                "-U",
                str(p["user"]),
                f"--pwfile={pwfile}",
                "-A",
                "scram-sha-256",
                "-E",
                "UTF8",
            ],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
        )
    finally:
        pwfile.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise LocalRuntimeError(f"Could not create the database: {proc.stderr.strip()[-400:]}")


async def _ensure_database() -> None:
    import asyncpg

    p = db_params()
    conn = await asyncpg.connect(
        host=p["host"], port=p["port"], user=p["user"], password=p["password"], database="postgres"
    )
    try:
        name = str(p["database"])
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            quoted = name.replace('"', '""')
            await conn.execute(f'CREATE DATABASE "{quoted}"')
    finally:
        await conn.close()


def _running_port() -> int | None:
    """The port our running database says it listens on."""
    try:
        return int((pgdata_dir() / "postmaster.pid").read_text(encoding="utf-8").splitlines()[3])
    except (OSError, ValueError, IndexError):
        return None


async def _probe_postgres() -> str:
    """Who holds the database port: "login" (accepts us), "other-copy" or "refused"."""
    import asyncpg

    p = db_params()
    conn = None
    for database in (str(p["database"]), "postgres"):
        try:
            conn = await asyncpg.connect(
                host=p["host"],
                port=p["port"],
                user=p["user"],
                password=p["password"],
                database=database,
                timeout=10,
            )
            break
        except asyncpg.InvalidCatalogNameError:
            continue  # the password was accepted; that database does not exist yet
        except asyncpg.CannotConnectNowError as exc:
            raise LocalRuntimeError(
                f"The database on port {p['port']} is still starting or stopping. Try again shortly."
            ) from exc
        except Exception:
            return "refused"  # wrong password, or not a database at all
    if conn is None:
        return "login"
    try:
        folder = await conn.fetchval("SHOW data_directory")
    except asyncpg.PostgresError:
        folder = None
    finally:
        await conn.close()
    # This copy has no database yet, so one kept in a .solid_runtime folder is another copy's.
    if folder and Path(folder).parent.name == ".solid_runtime":
        return "other-copy"
    return "login"


def _taken_ports() -> set[int]:
    return {int(db_params()["port"]), redis_port(), settings.api_port, settings.ui_port}


def _database_url(*, port: int | None = None, password: str | None = None) -> str:
    """DATABASE_URL with the given parts replaced (``set`` leaves a None part as it was)."""
    url = make_url(settings.database_url).set(port=port, password=password)
    return url.render_as_string(hide_password=False)


def _move_database_port() -> int:
    busy = int(db_params()["port"])
    port = local_setup.choose_port(busy + 1, _taken_ports())
    local_setup.save_setting("DATABASE_URL", _database_url(port=port))
    local_setup.mirror_env_value("POSTGRES_PORT", str(port))
    print(f"Port {busy} is used by another program; this app's database now uses port {port}.")
    return port


def _refuse_lost_database() -> None:
    """No database was found: go on only when this really is a new install.

    Otherwise a new password would be written to .env and the real database, once its drive is
    back, would no longer accept it.
    """
    if settings.data_dir.strip() and not data_root().is_dir():
        raise LocalRuntimeError(
            f"The database folder {data_root()} (DATA_DIR in .env) was not found. Is its drive "
            "connected? Connect it and start again. For a new, empty database, create the folder."
        )
    log = RUNTIME_DIR / "logs" / "postgres.log"  # written only once a database was started
    if log.is_file() and log.stat().st_size:
        raise LocalRuntimeError(
            f"A database ran here before, but there is none in {pgdata_dir()}. Connect its drive "
            "or correct DATA_DIR in .env. To start an empty database on purpose, rename "
            f"{log} and start again."
        )


def _secure_new_install() -> None:
    """Before the first database is created: replace the published passwords with random ones."""
    if str(db_params()["password"]) != SHIPPED_DB_PASSWORD:
        return
    if local_setup.set_in_environment("DATABASE_URL"):
        return
    password = local_setup.new_password()
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    (RUNTIME_DIR / GENERATED_MARKER).touch()
    # Saved before the database is created, so a run that fails half way uses the same one.
    local_setup.save_setting("DATABASE_URL", _database_url(password=password))
    local_setup.mirror_env_value("POSTGRES_PASSWORD", password)
    redis_url = make_url(settings.redis_url)
    if (
        not redis_url.password
        and (redis_url.host or "localhost") in LOCAL_HOSTS
        and not local_setup.set_in_environment("REDIS_URL")
    ):
        # An empty user name is needed, or the address is written without the password.
        with_password = redis_url.set(
            username=redis_url.username or "", password=local_setup.new_password()
        )
        local_setup.save_setting("REDIS_URL", with_password.render_as_string(hide_password=False))


def _start_cluster(port: int) -> None:
    log = RUNTIME_DIR / "logs" / "postgres.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    options = f"-p {port} -c listen_addresses=localhost"
    if _pg_ctl("-o", options, "-l", str(log), "-w", "-t", "120", "start") != 0:
        raise LocalRuntimeError(f"PostgreSQL did not start. See {log}")


def start_postgres() -> str:
    p = db_params()
    if p["host"] not in LOCAL_HOSTS:
        asyncio.run(_ensure_database())
        return f"Using the database server on {p['host']}."
    port = int(p["port"])
    try:
        if uses_local_database() and _pg_ctl("status") == 0:
            running = _running_port()
            if running and running != port:
                local_setup.save_setting("DATABASE_URL", _database_url(port=running))
                port = running
        elif uses_local_database():
            # Our data is here, so whoever holds the port is not our database: never connect to it.
            if not local_setup.port_is_free(port):
                port = _move_database_port()
            _start_cluster(port)
        else:
            found = None
            if not local_setup.port_is_free(port):
                found = asyncio.run(_probe_postgres())
                if found == "login":
                    asyncio.run(_ensure_database())
                    return f"Using the database already running on port {port}."
            _refuse_lost_database()  # before anything in .env changes
            if found:
                ours_to_change = (
                    str(p["password"]) == SHIPPED_DB_PASSWORD
                    or (RUNTIME_DIR / GENERATED_MARKER).exists()
                )
                if found == "refused" and not ours_to_change:
                    raise LocalRuntimeError(
                        f"Port {port} is used by a database that does not accept the password in "
                        "DATABASE_URL (.env). Stop that program, or change the address in .env."
                    )
                port = _move_database_port()
            _secure_new_install()
            _create_cluster()
            _start_cluster(port)
    except local_setup.SetupError as exc:
        raise LocalRuntimeError(str(exc)) from exc
    asyncio.run(_ensure_database())
    return f"PostgreSQL ready on port {port}."


def stop_postgres() -> str:
    if not uses_local_database() or _pg_ctl("status") != 0:
        return "PostgreSQL was not running."
    if _pg_ctl("stop", "-m", "fast", "-w") != 0:
        raise LocalRuntimeError("PostgreSQL did not stop.")
    return "PostgreSQL stopped."


# ------------------------------------------------------------------ Redis
def redis_server_path() -> str | None:
    found = sorted((RUNTIME_DIR / "redis").rglob("redis-server.exe")) if IS_WINDOWS else []
    if found:
        return str(found[0])
    return shutil.which("redis-server")


def download_redis() -> str:
    """Fetch the pinned Windows Redis build once and verify its fingerprint before unpacking."""
    existing = redis_server_path()
    if existing:
        return existing
    if not IS_WINDOWS:
        raise LocalRuntimeError("Install redis-server with your package manager.")
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    archive = RUNTIME_DIR / REDIS_ARCHIVE
    urllib.request.urlretrieve(REDIS_URL, archive)  # fixed https URL
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != REDIS_SHA256:
        archive.unlink()
        raise LocalRuntimeError("Redis download did not match its expected fingerprint.")
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(RUNTIME_DIR / "redis")
    archive.unlink()
    path = redis_server_path()
    if path is None:
        raise LocalRuntimeError("redis-server.exe was not inside the downloaded archive.")
    return path


def instance_id() -> str:
    """A random name for this copy of the app, kept in its runtime folder."""
    path = RUNTIME_DIR / "instance-id"
    if not path.exists():
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(8), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def _redis_client():
    import redis

    return redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5)


def _probe_redis() -> str:
    """Who holds the Redis port: "ours", "other-copy", "users" (their own server) or "refused"."""
    import redis

    client = _redis_client()
    try:
        client.ping()
        try:
            dbfilename = client.config_get("dbfilename").get("dbfilename")
        except redis.ResponseError:
            return "users"  # a server that does not let us look at its settings
        if dbfilename != REDIS_DBFILE:
            return "users"
        owner = client.get(REDIS_OWNER_KEY)
        if owner and owner != instance_id():
            return "other-copy"
        return "ours"
    except redis.RedisError:
        return "refused"
    finally:
        client.close()


def _claim_redis() -> None:
    """Mark the Redis as this copy's. It may still be loading its data, so try for a while."""
    import redis

    client = _redis_client()
    try:
        for _ in range(20):
            try:
                client.set(REDIS_OWNER_KEY, instance_id(), nx=True)
                return
            except redis.BusyLoadingError:
                time.sleep(0.5)
    finally:
        client.close()


def start_redis() -> str:
    url = make_url(settings.redis_url)
    if (url.host or "localhost") not in LOCAL_HOSTS:
        return f"Using the Redis server on {url.host}."
    port = redis_port()
    if not local_setup.port_is_free(port):
        found = _probe_redis()
        if found == "ours":
            _claim_redis()
        if found in ("ours", "users"):
            return f"Redis already running on port {port}."
        try:
            busy, port = port, local_setup.choose_port(port + 1, _taken_ports())
            url = url.set(port=port)
            local_setup.save_setting("REDIS_URL", url.render_as_string(hide_password=False))
        except local_setup.SetupError as exc:
            raise LocalRuntimeError(str(exc)) from exc
        local_setup.mirror_env_value("REDIS_PORT", str(port))
        print(f"Port {busy} is used by another program; this app's Redis now uses port {port}.")
    server = download_redis()
    data = data_root() / "redis-data"
    data.mkdir(parents=True, exist_ok=True)
    log = RUNTIME_DIR / "logs" / "redis.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    args = [server]
    # The password goes in a short-lived settings file: a command line can be seen by other users.
    conf = data / "redis.conf"
    if url.password:
        escaped = str(url.password).replace("\\", "\\\\").replace('"', '\\"')
        local_setup.write_private(conf, f'requirepass "{escaped}"\n')
        args.append(conf.name)  # relative to cwd, so no Windows path to translate
    args += ["--bind", "127.0.0.1", "-::1", "--port", str(port), "--appendonly", "yes"]
    args += ["--dbfilename", REDIS_DBFILE]
    try:
        with log.open("ab") as out:
            subprocess.Popen(
                args,
                cwd=data,
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW | _NEW_GROUP,
            )
        if not _wait_for_port(port, 30):
            raise LocalRuntimeError(f"Redis did not start. See {log}")
        _claim_redis()
    finally:
        conf.unlink(missing_ok=True)  # our own temporary file
    return f"Redis ready on port {port}."


def stop_redis() -> str:
    """Stop Redis only if this copy of Solid Engine started it."""
    import redis

    if not port_open(redis_port()):
        return "Redis was not running."
    if _probe_redis() != "ours":
        return "Redis on this port was not started by this copy of Solid Engine; left it alone."
    client = _redis_client()
    try:
        client.shutdown()
    except redis.ConnectionError:
        pass  # the server closes the connection as it exits
    finally:
        client.close()
    return "Redis stopped."
