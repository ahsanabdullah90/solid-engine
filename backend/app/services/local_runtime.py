"""Run PostgreSQL (+pgvector) and Redis directly on the computer, without Docker.

PostgreSQL and pgvector are a pinned, hash-checked download (``DB_FILES=pgserver`` goes back to
the ``pgserver`` package they replace); on Windows, Redis is a pinned, hash-checked build from
redis-windows. Everything lives in
``<project>/.solid_runtime/`` and listens on this computer only. Connection details come from
``DATABASE_URL`` / ``REDIS_URL``, so the app is configured the same way as with Docker.

A port held by another program does not stop the app: its own database or Redis moves to the next
free port and ``.env`` is updated. A new database gets generated passwords; an existing one keeps
its password.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import importlib.util
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy.engine import make_url

from app.config import settings
from app.paths import BUNDLED_DIR, RUNTIME_DIR
from app.services import local_setup

IS_WINDOWS = sys.platform == "win32"

# PostgreSQL: one pinned, hash-checked archive per kind of computer. It is the pixeltable-pgserver
# wheel (same MinGW build as pgserver on Windows), used as a zip file only: nothing of it is
# installed or imported, and only the parts the app runs are unpacked.
PG_MAJOR = "16"
PG_FILES_VERSION = "16.15"
PGVECTOR_VERSION = "0.8.7"
PG_FILES_HOST = "https://files.pythonhosted.org/packages/"
PG_ARCHIVES: dict[tuple[str, str], tuple[str, str, int]] = {
    ("win32", "x86_64"): (
        "1e/c2/7a559317bb92481875632a5ef5a16660a2546c5a23541f2839111c1c2eea/"
        "pixeltable_pgserver-0.7.2-cp312-cp312-win_amd64.whl",
        "e2fa98e1da30c69e53290b953a4d7926c6b6f7d2ef020d658e85d5b07b4a96ad",
        29_366_153,
    ),
    ("linux", "x86_64"): (
        "80/fa/50ec3c6c634b1229aa796a1edf73ecbb857340b8569a6b87d5f563a6a2f6/"
        "pixeltable_pgserver-0.7.2-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
        "3a7c7f325f15505931c79628c0e273ce76b6125254262b06c653812885d170aa",
        24_721_748,
    ),
}
# pgvector is our own build (.github/scripts/pgvector_build.py): the one inside the wheel only runs
# on processors like its build machine's. Address, SHA-256 and size per kind of computer.
PGVECTOR_RELEASE = (
    "https://github.com/ahsanabdullah90/solid-engine/releases/download/"
    f"db-files-pgvector-{PGVECTOR_VERSION}-pg{PG_FILES_VERSION}/"
    f"pgvector-{PGVECTOR_VERSION}-pg{PG_FILES_VERSION}-"
)
PGVECTOR_ARCHIVES: dict[tuple[str, str], tuple[str, str, int]] = {
    ("win32", "x86_64"): (
        PGVECTOR_RELEASE + "win32-x86_64.zip",
        "ecfbcbe9f6305a2246b8958475bc7f16bed1a4d4fa1fc2422dabc7254b9d4987",
        123_227,
    ),
    ("linux", "x86_64"): (
        PGVECTOR_RELEASE + "linux-x86_64.zip",
        "19ad4983187e670a71209fbabadfefb162362214a76a1308c33390fe12535e14",
        126_365,
    ),
}
_PG_PREFIX = "pixeltable_pgserver/pginstall/"
# Linux keeps the client library beside the package. Its other libraries there (readline, GPL)
# belong to psql, which the app does not use and does not unpack.
_PG_LINUX_LIBS = "pixeltable_pgserver.libs/"
_PGVECTOR_MEMBERS = ("lib/postgresql/vector.", "share/postgresql/extension/vector", "LICENSE")

# Written into a database folder once the pinned files are the ones that open it.
SWITCH_RECORD = "solid-engine-db-files.json"
# The copy of the database folder made just before that. The app never deletes it.
COPY_NAME = "pgdata.before-4a"
_COPY_SPARE_BYTES = 200 * 1024**2
# A folder the pinned files made has their pgvector version in it, which pgserver's cannot serve.
_OWN_FILES_ONLY = (
    "This database was made with the current database files, and the earlier ones cannot open it."
)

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
SHIPPED_DB_PASSWORD = "solid_password"  # noqa: S105 - the placeholder in .env.example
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


def keeps_pgserver() -> bool:
    """True when .env asks for the database files used before the pinned ones."""
    wanted = settings.db_files.strip().lower()
    if wanted not in ("", "pinned", "pgserver"):
        raise LocalRuntimeError("DB_FILES in .env can only be empty or 'pgserver'.")
    return wanted == "pgserver"


def switched_to_pinned() -> bool:
    return (pgdata_dir() / SWITCH_RECORD).is_file()


def made_by_pinned() -> bool:
    """Whether the pinned files made this database folder: there was nothing older to copy.

    A record that cannot be read counts as yes, so the earlier files never open a folder that
    may be too new for them.
    """
    if not switched_to_pinned():
        return False
    try:
        record = json.loads((pgdata_dir() / SWITCH_RECORD).read_text(encoding="utf-8"))
        return record["copy"] is None
    except (OSError, ValueError, KeyError, TypeError):
        return True


def _short_name(path: Path) -> str | None:
    """Windows' short (8.3) way of writing an existing path, when its drive keeps one."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    return buffer.value if 0 < length < len(buffer) else None


def postgres_path(path: str | Path) -> str:
    """How to write a path for a PostgreSQL program. They fail on letters other than English
    ones in some places, so on Windows such a path is written by its short names. Nothing is
    moved or kept: it is worked out again each time. Without short names it stays as it is."""
    path = Path(path)
    if not IS_WINDOWS or str(path).isascii():
        return str(path)
    there = next((p for p in (path, *path.parents) if p.exists()), None)
    if there is None:
        return str(path)
    short = _short_name(there)
    if not short or not short.isascii():
        return str(path)
    return str(Path(short) / path.relative_to(there))


def pg_binary(name: str) -> str | None:
    """Path to a PostgreSQL program: the pinned files, or ``pgserver``'s until a database
    folder made before them has been copied and switched. A folder the pinned files made only
    ever gets theirs."""
    if made_by_pinned():
        return pinned_pg_binary(name)
    if not keeps_pgserver() and (switched_to_pinned() or not uses_local_database()):
        pinned = pinned_pg_binary(name)
        if pinned:
            return pinned
    return pgserver_binary(name)


def pgserver_binary(name: str) -> str | None:
    """Path to a PostgreSQL program shipped in ``pgserver``, without importing the package."""
    spec = importlib.util.find_spec("pgserver")
    if spec is None or not spec.submodule_search_locations:
        return None
    exe = Path(spec.submodule_search_locations[0]) / "pginstall" / "bin"
    exe = exe / (f"{name}.exe" if IS_WINDOWS else name)
    return postgres_path(exe) if exe.exists() else None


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


def _table_count(database: str) -> int:
    """How many tables of the app a database holds."""
    import psycopg

    p = db_params()
    query = "select count(*) from information_schema.tables where table_schema='public'"
    try:
        with psycopg.connect(
            host=str(p["host"]),
            port=int(p["port"]),
            user=str(p["user"]),
            password=str(p["password"]),
            dbname=database,
            connect_timeout=10,
        ) as conn:
            row = conn.execute(query).fetchone()
    except psycopg.Error as exc:
        raise LocalRuntimeError(f"The restored copy could not be read: {exc}") from exc
    return int(row[0]) if row else 0


def drop_check_databases() -> None:
    """Remove check databases a stopped run or a power cut left. Only names with the prefix."""
    import psycopg

    p = db_params()
    try:
        with psycopg.connect(
            host=str(p["host"]),
            port=int(p["port"]),
            user=str(p["user"]),
            password=str(p["password"]),
            dbname=str(p["database"]),
            connect_timeout=10,
        ) as conn:
            names = conn.execute(
                "select datname from pg_database where starts_with(datname, %s)",
                (RESTORE_CHECK_PREFIX,),
            ).fetchall()
    except psycopg.Error as exc:
        raise LocalRuntimeError(f"The database did not answer: {exc}") from exc
    for (name,) in names:
        if name != p["database"]:
            _pg_client("dropdb", "--if-exists", name)


def read_check_database(database: str, query: str) -> list[tuple]:
    import psycopg

    p = db_params()
    try:
        with psycopg.connect(
            host=str(p["host"]),
            port=int(p["port"]),
            user=str(p["user"]),
            password=str(p["password"]),
            dbname=database,
            connect_timeout=10,
        ) as conn:
            return conn.execute(query).fetchall()
    except psycopg.Error as exc:
        raise LocalRuntimeError(f"The restored copy could not be read: {exc}") from exc


def restore_dump_to_check_database(
    dump: Path, check_db: str, read: Callable[[str], None] | None = None
) -> str:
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
            postgres_path(dump),
        )
        if restored.returncode != 0:
            raise LocalRuntimeError(
                restored.stderr.decode("utf-8", "replace").strip() or "pg_restore failed"
            )
        count = _table_count(check_db)
        if count == 0:
            raise LocalRuntimeError("The restored copy has no tables.")
        if read:
            read(check_db)  # while the restored copy still exists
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


# ------------------------------------------------------------------ PostgreSQL files
def _platform_key() -> tuple[str, str]:
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return system, machine


PG_FILES_FOLDER = f"{PG_FILES_VERSION}-pgvector-{PGVECTOR_VERSION}"


def pg_files_dir() -> Path:
    """The installer's own copy when there is one, else the downloaded one."""
    if BUNDLED_DIR and (bundled := BUNDLED_DIR / "postgres" / PG_FILES_FOLDER).is_dir():
        return bundled
    return RUNTIME_DIR / "postgres" / PG_FILES_FOLDER


def pinned_pg_binary(name: str) -> str | None:
    """Path to a program in the downloaded PostgreSQL files, when they are there."""
    exe = pg_files_dir() / _PG_PREFIX / "bin" / (f"{name}.exe" if IS_WINDOWS else name)
    return postgres_path(exe) if exe.is_file() else None


def _wanted_member(member: str) -> bool:
    """Whether a file of the archive is one the app runs."""
    if member.endswith("/"):
        return False
    if member.startswith(_PG_LINUX_LIBS):
        library = member.removeprefix(_PG_LINUX_LIBS)
        return library.startswith("libpq-") and member.endswith(f".so.5.{PG_MAJOR}")
    if not member.startswith(_PG_PREFIX):
        return False
    rest = member.removeprefix(_PG_PREFIX)
    if rest.startswith(("include/", "lib/pkgconfig/")) or rest.endswith(".a"):
        return False
    if any(part.startswith("vector") for part in rest.split("/")):
        return False  # the wheel's pgvector must never be loaded
    return rest not in ("bin/psql", "bin/psql.exe")


def _fetch_checked(url: str, target: Path, sha256: str, size: int) -> None:
    """Download to `target`; keep it only when it has the expected size and fingerprint."""
    digest, received = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(url, timeout=60) as answer, target.open("wb") as out:  # noqa: S310
            while chunk := answer.read(1024 * 1024):
                received += len(chunk)
                if received > size:
                    break
                digest.update(chunk)
                out.write(chunk)
    except (OSError, http.client.HTTPException) as exc:
        target.unlink(missing_ok=True)  # our own unfinished download
        raise LocalRuntimeError(f"The database files could not be downloaded: {exc}") from exc
    if received != size or digest.hexdigest() != sha256:
        target.unlink()
        raise LocalRuntimeError("The database download did not match its expected fingerprint.")


def _unpack(archive: Path, folder: Path, wanted: Callable[[str], bool]) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            if info.is_dir() or not wanted(info.filename):
                continue
            path = PurePosixPath(info.filename)
            if ".." in path.parts or path.is_absolute() or "\\" in info.filename:
                raise LocalRuntimeError("The database archive holds a path it should not.")
            target = folder / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
            if info.external_attr >> 16 & 0o111:
                target.chmod(0o755)


def pinned_files_available() -> bool:
    """Whether the pinned files are here, or can be downloaded for this kind of computer."""
    key = _platform_key()
    return pg_files_dir().is_dir() or (key in PG_ARCHIVES and key in PGVECTOR_ARCHIVES)


def download_postgres(into: Path | None = None) -> Path:
    """Fetch and unpack the pinned PostgreSQL and pgvector files once. Returns their folder.
    ``into`` is for the installer's build.

    The folder appears under its final name only when everything in it was unpacked.
    """
    folder = into or pg_files_dir()
    if folder.is_dir():
        return folder
    if not pinned_files_available():
        raise LocalRuntimeError("There are no database files for this kind of computer.")
    path, sha256, size = PG_ARCHIVES[_platform_key()]
    vector_url, vector_sha256, vector_size = PGVECTOR_ARCHIVES[_platform_key()]
    server = folder.parent / "server.part"
    vector = folder.parent / "pgvector.part"
    unfinished = folder.with_name(folder.name + ".unpacking")
    total = (size + vector_size) / 1024**2
    print(f"Downloading the database files ({total:.0f} MB)...", flush=True)
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        _fetch_checked(PG_FILES_HOST + path, server, sha256, size)
        _fetch_checked(vector_url, vector, vector_sha256, vector_size)
        if unfinished.exists():
            shutil.rmtree(unfinished)  # our own half-unpacked program files
        _unpack(server, unfinished, _wanted_member)
        _unpack(vector, unfinished / _PG_PREFIX, lambda name: name.startswith(_PGVECTOR_MEMBERS))
        unfinished.rename(folder)
    except (OSError, zipfile.BadZipFile) as exc:  # a full disk, or a scanner holding a file
        raise LocalRuntimeError(f"The database files could not be unpacked: {exc}") from exc
    for part in (server, vector):
        with contextlib.suppress(OSError):  # the files are in place; a leftover does no harm
            part.unlink()
    return folder


# ------------------------------------------------------------------ the switch to the pinned files
def _check_major() -> None:
    """A folder of another major version cannot be opened, and must not be touched."""
    try:
        found = (pgdata_dir() / "PG_VERSION").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise LocalRuntimeError(f"The database folder {pgdata_dir()} could not be read.") from exc
    if found != PG_MAJOR:
        raise LocalRuntimeError(
            f"The database folder {pgdata_dir()} was made by PostgreSQL {found}. This version of "
            f"the app opens PostgreSQL {PG_MAJOR} only. Nothing was changed."
        )


def _require_own_files() -> None:
    """Refuse to go on when only the pinned files may open the folder and they cannot be used."""
    if not made_by_pinned():
        return
    if keeps_pgserver():
        raise LocalRuntimeError(
            f"{_OWN_FILES_ONLY} Remove the line DB_FILES=pgserver from .env and start again."
        )
    try:
        download_postgres()
    except LocalRuntimeError as exc:
        raise LocalRuntimeError(f"{exc}\n{_OWN_FILES_ONLY} Nothing was changed.") from exc


def _switch_waits() -> bool:
    return uses_local_database() and not keeps_pgserver() and not switched_to_pinned()


def _record_switch(copy: Path | None) -> None:
    record = pgdata_dir() / SWITCH_RECORD
    unfinished = record.with_suffix(".tmp")
    unfinished.write_text(
        json.dumps(
            {
                "files": f"PostgreSQL {PG_FILES_VERSION}, pgvector {PGVECTOR_VERSION}",
                "copy": str(copy) if copy else None,
                "switched_at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
        ),
        encoding="utf-8",
    )
    os.replace(unfinished, record)


def database_copy_folders() -> list[Path]:
    """The copies of the database folder made at the switch. They hold private data."""
    found = {p for p in data_root().glob(f"{COPY_NAME}*") if p.is_dir()}
    try:
        # A database moved with move-data since then left its copy in the old place.
        record = json.loads((pgdata_dir() / SWITCH_RECORD).read_text(encoding="utf-8"))
        if record["copy"] and Path(record["copy"]).is_dir():
            found.add(Path(record["copy"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass  # no record, or not one of ours
    return sorted(found)


def _copy_before_switch() -> Path:
    """A checked copy of the stopped database folder, under its final name only when complete."""
    from app.services.data_move import DataMoveError, copy_verified

    source = pgdata_dir()
    needed = sum(f.stat().st_size for f in source.rglob("*") if f.is_file())
    needed += needed // 10 + _COPY_SPARE_BYTES
    if shutil.disk_usage(data_root()).free < needed:
        raise LocalRuntimeError(
            f"Not enough free space to copy the database first: {needed / 1024**2:.0f} MB is "
            f"needed in {data_root()}."
        )
    final = data_root() / COPY_NAME
    if final.exists():
        final = data_root() / f"{COPY_NAME}-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    unfinished = data_root() / f"{COPY_NAME}.partial"
    print("Copying the database folder once before the new database files open it...", flush=True)
    try:
        if unfinished.exists():
            shutil.rmtree(unfinished)  # our own unfinished copy; the database itself is untouched
        copy_verified(source, unfinished)
        unfinished.rename(final)
    except (OSError, shutil.Error, DataMoveError) as exc:
        raise LocalRuntimeError(f"The database folder could not be copied first: {exc}") from exc
    return final


def _stop_for_switch() -> None:
    """Stop a database left running on the old files, so that it can be copied."""
    if not pinned_files_available():
        return
    try:
        local_setup.refuse_if_running()
    except local_setup.SetupError:
        return  # the app is using it: switch at a later start
    if _pg_ctl("stop", "-m", "fast", "-w") != 0:
        print("The database is still running; the new database files wait for a later start.")


def _prepare_files() -> None:
    """Have the PostgreSQL files ready while the database is stopped.

    A folder made before the pinned files is copied once before they open it. When they cannot be
    downloaded or the folder cannot be copied, the earlier files open the database and the message
    says why. A folder the pinned files made never gets here without them.
    """
    if keeps_pgserver():
        if pgserver_binary("pg_ctl") is None:
            raise LocalRuntimeError(
                "DB_FILES=pgserver is set, but the pgserver package is not installed. "
                "Remove that line from .env."
            )
        return
    if not pinned_files_available() and pgserver_binary("pg_ctl") is not None:
        return
    try:
        download_postgres()
        if _switch_waits():
            _record_switch(_copy_before_switch())
    except (LocalRuntimeError, OSError, zipfile.BadZipFile) as exc:
        if pgserver_binary("pg_ctl") is None:
            raise LocalRuntimeError(str(exc)) from exc
        instead = (
            "The earlier database files open your database for this start."
            if switched_to_pinned()
            else "The database files from before stay in use for now."
        )
        print(f"{exc}\n{instead}")


# ------------------------------------------------------------------ PostgreSQL
def _refuse_a_folder_postgres_cannot_name() -> None:
    """On Windows a new database cannot be made when the programs' path has letters such as ë,
    or the data's path has letters this Windows cannot write at all, and the drive keeps no
    short names to say them with. initdb fails with a message about bytes, so say what is
    wrong instead."""
    if not IS_WINDOWS:
        return
    for folder, english_only in ((pg_files_dir(), True), (pgdata_dir(), False)):
        said = postgres_path(folder)
        try:
            usable = said.isascii() or (not english_only and bool(said.encode("mbcs", "strict")))
        except UnicodeEncodeError:
            usable = False
        if not usable:
            raise LocalRuntimeError(
                f"The database cannot be made in a folder whose name has letters other than "
                f"English ones, on a drive without short folder names: {folder}\nMove Solid "
                "Engine (or DATA_DIR) to a folder named with English letters, then start again."
            )


def _pg_ctl(*args: str) -> int:
    binary = pg_binary("pg_ctl") or pinned_pg_binary("pg_ctl")
    if binary is None:
        download_postgres()
        binary = pinned_pg_binary("pg_ctl")
    if binary is None:
        raise LocalRuntimeError(
            "The database files are missing. Connect to the internet and start again."
        )
    # No pipes: the server process would inherit them and this call would never return.
    return subprocess.run(
        [binary, "-D", postgres_path(pgdata_dir()), *args],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
        timeout=180,
    ).returncode


INITDB_SECONDS = 30 * 60  # a first database takes seconds, on a slow disk a few minutes


def _create_cluster() -> None:
    initdb = pg_binary("initdb")
    if initdb is None:
        raise LocalRuntimeError(
            "The database files are missing. Connect to the internet and start again."
        )
    p = db_params()
    if not p["password"]:
        raise LocalRuntimeError("DATABASE_URL needs a password to create the local database.")
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    data_root().mkdir(parents=True, exist_ok=True)
    target = pgdata_dir()
    if target.is_dir() and any(target.iterdir()):
        raise LocalRuntimeError(
            f"The database folder {target} is not empty and holds no database. Nothing was changed."
        )
    # Made beside its place and renamed only when whole: initdb writes PG_VERSION early, so a
    # half-made folder in the real place would be taken for a database at the next start.
    making = target.with_name("pgdata.new")
    if making.exists():
        _set_aside_unfinished(making)
    pwfile = RUNTIME_DIR / "initdb.pw"
    local_setup.write_private(pwfile, str(p["password"]))
    try:
        code, said = _run_initdb(
            [
                initdb,
                "-D",
                postgres_path(making),
                "-U",
                str(p["user"]),
                f"--pwfile={postgres_path(pwfile)}",
                "-A",
                "scram-sha-256",
                "-E",
                "UTF8",
            ]
        )
    finally:
        pwfile.unlink(missing_ok=True)
    if code != 0:
        # initdb can end with nothing to say (Windows could not start it, or a program it
        # started could not): the exit code is then all there is.
        raise LocalRuntimeError(f"Could not create the database (exit code {code}): {said[-400:]}")
    if target.is_dir():
        target.rmdir()  # empty, checked above
    _rename_when_free(making, target)
    if initdb == pinned_pg_binary("initdb"):
        _record_switch(None)  # nothing older to copy or to go back to


def _set_aside_unfinished(folder: Path) -> None:
    """A database that was never finished is kept under another name, not removed."""
    number = 1
    while (kept := folder.with_name(f"pgdata.unfinished-{number}")).exists():
        number += 1
    _rename_when_free(folder, kept)


def _rename_when_free(folder: Path, name: Path) -> None:
    for left in range(9, -1, -1):
        try:
            folder.rename(name)
            return
        except PermissionError:  # a virus scanner looking at new files
            if not left:
                raise LocalRuntimeError(
                    f"{folder} is in use and could not be renamed. Start again."
                ) from None
            time.sleep(1)


def _run_initdb(command: list[str]) -> tuple[int, str]:
    """(exit code, what it said). Ended, with what it started, if it takes `INITDB_SECONDS`
    or the start is interrupted.

    No pipes: a program that initdb started would hold them open after initdb is ended.
    """
    with tempfile.TemporaryFile(dir=RUNTIME_DIR) as out:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT
        )
        try:
            code = process.wait(INITDB_SECONDS)
        except subprocess.TimeoutExpired:
            _end_with_children(process)
            raise LocalRuntimeError(
                f"Creating the database did not finish in {INITDB_SECONDS // 60} minutes, so it "
                "was stopped. Start again."
            ) from None
        except BaseException:  # window closed, Ctrl+C: nothing is left running
            _end_with_children(process)
            raise
        out.seek(0)
        return code, out.read().decode(errors="replace").strip()


def _end_with_children(process: subprocess.Popen[bytes]) -> None:
    import psutil  # here: build scripts import this module without it

    try:
        family = psutil.Process(process.pid).children(recursive=True)
    except psutil.Error:
        family = []
    for child in family:
        with contextlib.suppress(psutil.Error):
            child.kill()
    process.kill()
    process.wait(30)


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


def _in_a_copys_runtime_folder(folder: str) -> bool:
    """Whether a server's data folder is the one a copy of the app keeps in ``.solid_runtime``.
    A server started by short names says them back, so the long names are asked for first."""
    return Path(folder).resolve().parent.name == ".solid_runtime"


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
    if folder and _in_a_copys_runtime_folder(folder):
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
    options = f"-p {port} -c listen_addresses=localhost -c log_error_verbosity=terse"
    if _pg_ctl("-o", options, "-l", postgres_path(log), "-w", "-t", "120", "start") != 0:
        back = ""
        switched = switched_to_pinned() and not made_by_pinned()
        if switched and not keeps_pgserver() and pgserver_binary("pg_ctl"):
            back = (
                " To go back to the database files from before, add the line DB_FILES=pgserver "
                "to .env and start again."
            )
        raise LocalRuntimeError(f"PostgreSQL did not start. See {log}.{back}")


def start_postgres() -> str:
    used = _ready_postgres(take_over=False)
    if used:
        return used
    port = int(db_params()["port"])
    _start_cluster(port)
    asyncio.run(_ensure_database())
    return f"PostgreSQL ready on port {port}."


def _ready_postgres(*, take_over: bool) -> str | None:
    """Everything that comes before our database server is started.

    None when it has to be started now, on the port in DATABASE_URL; else what is used instead.
    With ``take_over`` a server of ours that was left running is stopped first, so that the
    caller can start it as its own.
    """
    p = db_params()
    if p["host"] not in LOCAL_HOSTS:
        asyncio.run(_ensure_database())
        return f"Using the database server on {p['host']}."
    port = int(p["port"])
    try:
        if uses_local_database():
            _check_major()
            _require_own_files()
            if _switch_waits() and _pg_ctl("status") == 0:
                _stop_for_switch()
        if take_over and uses_local_database() and _pg_ctl("status") == 0:
            if _pg_ctl("stop", "-m", "fast", "-w") != 0:
                raise LocalRuntimeError(
                    "The database left running by an earlier start did not stop."
                )
        if uses_local_database() and _pg_ctl("status") == 0:
            running = _running_port()
            if running and running != port:
                local_setup.save_setting("DATABASE_URL", _database_url(port=running))
                port = running
            asyncio.run(_ensure_database())
            return f"PostgreSQL ready on port {port}."
        if uses_local_database():
            # Our data is here, so whoever holds the port is not our database: never connect to it.
            _prepare_files()
            if not local_setup.port_is_free(port):
                _move_database_port()
        else:
            found = None
            if not local_setup.port_is_free(port):
                found = asyncio.run(_probe_postgres())
                if found == "login":
                    asyncio.run(_ensure_database())
                    return f"Using the database already running on port {port}."
            _refuse_lost_database()  # before anything in .env changes
            _refuse_a_folder_postgres_cannot_name()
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
            _prepare_files()
            _secure_new_install()
            _create_cluster()
    except local_setup.SetupError as exc:
        raise LocalRuntimeError(str(exc)) from exc
    return None


def stop_postgres() -> str:
    if not uses_local_database() or _pg_ctl("status") != 0:
        return "PostgreSQL was not running."
    if _pg_ctl("stop", "-m", "fast", "-w") != 0:
        raise LocalRuntimeError("PostgreSQL did not stop.")
    return "PostgreSQL stopped."


# ------------------------------------------------------------------ Redis
def redis_server_path() -> str | None:
    folders = [BUNDLED_DIR / "redis"] if BUNDLED_DIR else []
    for folder in [*folders, RUNTIME_DIR / "redis"]:
        if IS_WINDOWS and (found := sorted(folder.rglob("redis-server.exe"))):
            return str(found[0])
    return shutil.which("redis-server")


def fetch_redis(folder: Path) -> None:
    """The pinned Windows Redis build, checked, its programs and libraries unpacked into `folder`."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    archive = folder.parent / REDIS_ARCHIVE
    urllib.request.urlretrieve(REDIS_URL, archive)  # fixed https URL
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != REDIS_SHA256:
        archive.unlink()
        raise LocalRuntimeError("Redis download did not match its expected fingerprint.")
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(folder, [n for n in zf.namelist() if n.lower().endswith((".exe", ".dll"))])
    archive.unlink()


def download_redis() -> str:
    """Fetch the pinned Windows Redis build once and verify its fingerprint before unpacking."""
    existing = redis_server_path()
    if existing:
        return existing
    if not IS_WINDOWS:
        raise LocalRuntimeError("Install redis-server with your package manager.")
    fetch_redis(RUNTIME_DIR / "redis")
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


def _ready_redis(*, take_over: bool) -> str | None:
    """Like ``_ready_postgres``: None when our Redis has to be started on the port in REDIS_URL."""
    url = make_url(settings.redis_url)
    if (url.host or "localhost") not in LOCAL_HOSTS:
        return f"Using the Redis server on {url.host}."
    port = redis_port()
    if not local_setup.port_is_free(port):
        found = _probe_redis()
        if found == "ours" and take_over:
            _stop_redis_left_running(port)
            return None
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
    return None


def _stop_redis_left_running(port: int) -> None:
    stop_redis()
    for _ in range(60):
        if not port_open(port):
            return
        time.sleep(0.5)
    raise LocalRuntimeError("The Redis left running by an earlier start did not stop.")


def _redis_options() -> list[str]:
    return ["--appendonly", "yes", "--dbfilename", REDIS_DBFILE]


def start_redis() -> str:
    used = _ready_redis(take_over=False)
    if used:
        return used
    url = make_url(settings.redis_url)
    port = redis_port()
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
    args += ["--bind", "127.0.0.1", "-::1", "--port", str(port), *_redis_options()]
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


# ------------------------------------------------------------------ for the supervisor
def prepare_for_supervisor() -> dict:
    """Do everything that comes before the servers start, and say which servers to start.

    The supervisor starts them itself, so that they end when it does. A server that is not ours
    (another computer, or one the person runs) is left alone and not named.
    """
    wanted: dict = {"database": None, "redis": None}
    used = _ready_postgres(take_over=True)
    if used:
        print(used)
    else:
        binary = pg_binary("pg_ctl")
        if binary is None:
            raise LocalRuntimeError("The database files are missing.")
        wanted["database"] = {
            "binaries": str(Path(binary).parent),
            "data": postgres_path(pgdata_dir()),
            "port": int(db_params()["port"]),
            "log": postgres_path(RUNTIME_DIR / "logs" / "postgres.log"),
        }
    used = _ready_redis(take_over=True)
    if used:
        print(used)
    else:
        wanted["redis"] = {
            "server": download_redis(),
            "data": str(data_root() / "redis-data"),
            "port": redis_port(),
            "password": str(make_url(settings.redis_url).password or ""),
            "options": _redis_options(),
            "log": str(RUNTIME_DIR / "logs" / "redis.log"),
        }
    return wanted


def finish_start() -> None:
    """What needs the servers to be up: the app's database, and the mark on our Redis."""
    p = db_params()
    if p["host"] in LOCAL_HOSTS:
        asyncio.run(_ensure_database())
    url = make_url(settings.redis_url)
    if (url.host or "localhost") in LOCAL_HOSTS and _probe_redis() == "ours":
        _claim_redis()
