"""Move a clone's data into a data folder of its own, by copying it (4F).

Nothing in the clone is changed or removed: the only thing written there is the marker of
``app.move_state``, which stops the clone from running. Every step is written to the journal in
the new folder before the next one begins, and each can be done again after a power cut.

``Move`` is what the installed app drives: ``begin`` when the person clicks, ``run`` to go on,
``accept`` once the check start is good, ``cancel`` while that is still possible, and
``at_start`` to learn which of those is next.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

from app import move_state, paths, version
from app.config import Settings
from app.move_state import (
    CANCELLED,
    CANCELLING,
    COPIED,
    COPYING,
    DONE,
    DUMPING,
    MARKING,
    MOVED,
    MOVING,
    OWN_FOLDER,
    SWITCHED,
    TRYING,
    VERIFYING,
    Journal,
    Marker,
)
from app.services import database_copy, local_runtime, local_setup, secret_store
from app.services.hashing import compute_sha256, openable_path
from app.services.storage_places import (
    BACKUP_TARGET_KEY,
    cloud_folder_name,
    detect_cloud_sync_folders,
)

logger = logging.getLogger("solid_engine.folder_move")

CHOICES = "move-choices.json"
COUNTS = "move-counts.json"
DUMPS = "before-move"
# What the installed app itself may have in the new folder before and during a move.
_OWN_NAMES = {move_state.JOURNAL_NAME, f"{move_state.JOURNAL_NAME}.tmp", ".solid_logs", "updates"}
# Inside .solid_runtime, which the copy also goes into, the supervisor's own files.
_OWN_RUNTIME = {"supervisor.lock", "status", "logs"}
FRESH = "move-not-wanted.json"  # the person chose to start without the old copy's data
_SPARE_BYTES = 500 * 1024**2
# Settings of .env that name a file or folder.
PATH_SETTINGS = (
    "AGE_IDENTITY_FILE",
    "BACKUP_TARGET_DIR",
    "DATA_DIR",
    "GDRIVE_OAUTH_TOKEN_PATH",
    "MODELS_DIR",
    "RESTIC_PASSWORD_FILE",
    "SOLID_STOP_FILE",
    "THUMBNAIL_CACHE_DIR",
)
# Never carried over: a password file that lives only while Redis starts, and half copies.
_SKIPPED = ("redis.conf", "*.part", "postmaster.pid")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=")


class MoveRefused(RuntimeError):
    """A step cannot be taken. The message says why in plain words."""


@dataclass(frozen=True)
class Item:
    source: Path
    destination: Path
    # A database folder is always copied into a folder that was not there, never over a half copy.
    fresh: bool = False


@dataclass(frozen=True)
class Layout:
    """What has to be where, worked out from the clone and its .env."""

    database: str
    pgdata: Path
    items: tuple[Item, ...]
    env_text: str | None
    env: Mapping[str, str | None]


def _load(path: Path) -> dict[str, Any]:
    """One of the move's own notes. Written whole, so what cannot be read is damaged."""
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MoveRefused(f"{path} cannot be read. Cancel the move and start it again.") from exc
    return content if isinstance(content, dict) else {}


def _inside(path: Path, parent: Path) -> bool:
    return path.resolve().is_relative_to(parent.resolve())


def has_database(home: Path) -> bool:
    """The app has already made itself a database here, or been told where one is."""
    return (home / ".env").is_file() or (
        home / ".solid_runtime" / "pgdata" / "PG_VERSION"
    ).is_file()


def _not_ours(home: Path) -> list[Path]:
    """What is in the data folder besides the files the app itself puts there before a move."""
    found = [p for p in home.iterdir() if p.name not in (*_OWN_NAMES, ".solid_runtime", FRESH)]
    runtime = home / ".solid_runtime"
    if runtime.is_dir():
        found += [p for p in runtime.iterdir() if p.name not in _OWN_RUNTIME]
    return found


def layout(clone: Path, home: Path, *, models: bool = True) -> Layout:
    clone, home = clone.resolve(), home.resolve()
    env_file = clone / ".env"
    text = env_file.read_text(encoding="utf-8-sig") if env_file.is_file() else None
    env = {k.upper(): v for k, v in dotenv_values(env_file).items()} if text is not None else {}
    runtime = clone / ".solid_runtime"

    def place(value: str) -> Path:
        # The launchers start every part in backend/, so that is what a relative place means.
        path = Path(value).expanduser()
        return (path if path.is_absolute() else clone / "backend" / path).resolve()

    def there(path: Path) -> Path:
        return home / path.relative_to(clone)

    own = (env.get("DATA_DIR") or "").strip()
    data = place(own) if own else runtime
    database = COPIED if _inside(data, clone) else OWN_FOLDER
    items: list[Item] = []
    if database == COPIED:
        items += [Item(data / name, there(data / name), True) for name in ("pgdata", "redis-data")]
        items += [Item(data / n, there(data / n)) for n in ("before-update", "db_snapshots")]
    items += [Item(runtime / n, there(runtime / n)) for n in ("instance-id", "generated-password")]
    secrets = clone / "backend" / ".solid_cache" / "secrets"
    items.append(Item(secrets, there(secrets)))

    new_values: dict[str, str] = {}
    usual = {
        "THUMBNAIL_CACHE_DIR": clone / ".solid_cache" / "thumbnails",
        "MODELS_DIR": clone / ".solid_models",
        "GDRIVE_OAUTH_TOKEN_PATH": clone / "backend" / "gdrive_token.json",
    }
    for key in PATH_SETTINGS:
        value = (env.get(key) or "").strip()
        if value:
            path = place(value)
            if _inside(path, clone):
                new_values[key] = there(path).as_posix()
            elif not Path(value).expanduser().is_absolute():
                new_values[key] = path.as_posix()
        elif key in usual:
            path = usual[key]
        else:
            continue
        if key in ("DATA_DIR", "SOLID_STOP_FILE") or not _inside(path, clone):
            continue
        if key == "MODELS_DIR" and not models:
            continue
        items.append(Item(path, there(path)))
        if key == "GDRIVE_OAUTH_TOKEN_PATH" and not value and path.is_file():
            new_values[key] = there(path).as_posix()  # its usual place moves with the program
    return Layout(database, data / "pgdata", tuple(items), _rewritten(text, new_values), env)


def _rewritten(text: str | None, new_values: dict[str, str]) -> str | None:
    """The .env with these settings changed and every other line as it was."""
    if text is None and not new_values:
        return None
    left = dict(new_values)
    lines = []
    for line in (text or "").splitlines():
        match = _ENV_LINE.match(line)
        key = match.group(1).upper() if match else ""
        if key in new_values:
            left.pop(key, None)
            lines.append(f"{key}={_quoted(new_values[key])}")
        else:
            lines.append(line)
    lines += [f"{key}={_quoted(value)}" for key, value in left.items()]
    return "\n".join(lines) + "\n"


def _quoted(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


# ------------------------------------------------------------------ copying
def _files(root: Path) -> Iterator[tuple[Path, Path]]:
    """Every folder and file under a place, as (path, path relative to it). Folders come first."""
    if root.is_file():
        yield root, Path()
        return
    for folder, _, names in os.walk(openable_path(root)):
        base = Path(folder)
        relative = base.relative_to(openable_path(root))
        yield base, relative
        for name in sorted(names):
            if not any(Path(name).match(pattern) for pattern in _SKIPPED):
                yield base / name, relative / name


def _same(first: Path, second: Path) -> bool:
    if not second.is_file():
        return False
    digest = compute_sha256(first)
    return digest is not None and digest == compute_sha256(second)


def _flush(path: Path) -> None:
    with contextlib.suppress(PermissionError), path.open("r+b") as handle:
        os.fsync(handle.fileno())


def _copy_file(source: Path, destination: Path) -> None:
    if _same(source, destination):
        return
    part = destination.with_name(destination.name + ".part")
    shutil.copy2(source, part)
    _flush(part)
    os.replace(part, destination)


def _aside(path: Path, word: str) -> None:
    """Keep what is in the way, under a name of its own. Nothing is deleted."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    path.rename(path.with_name(f"{path.name}.{word}-{stamp}"))


def copy_item(item: Item) -> None:
    if not item.source.exists():
        return
    destination = openable_path(item.destination)
    if item.fresh and destination.exists():
        _aside(destination, "half")
    destination.parent.mkdir(parents=True, exist_ok=True)
    for source, relative in _files(item.source):
        target = destination / relative if relative != Path() else destination
        if source.is_dir():
            target.mkdir(exist_ok=True)
            shutil.copystat(source, target)  # PostgreSQL refuses a folder others may read
            move_state.sync_folder(target.parent)
        else:
            _copy_file(source, target)
    move_state.sync_folder(destination if destination.is_dir() else destination.parent)


def differences(item: Item) -> list[str]:
    """Names of what is not the same on both sides. Nothing is started to find out."""
    if not item.source.exists():
        return []
    destination = openable_path(item.destination)
    wanted = {r: s for s, r in _files(item.source) if not s.is_dir()}
    found = [
        (relative.name or destination.name)
        for relative, source in wanted.items()
        if not _same(source, destination / relative if relative != Path() else destination)
    ]
    if item.fresh and destination.is_dir():
        found += [r.name for s, r in _files(destination) if not s.is_dir() and r not in wanted]
    return found


# ------------------------------------------------------------------ the database programs
class Tools(Protocol):
    def running(self, pgdata: Path) -> bool: ...
    def stop(self, pgdata: Path) -> None: ...
    def served(self, pgdata: Path) -> contextlib.AbstractContextManager[int]: ...
    def shut_down(self, pgdata: Path) -> bool: ...
    def watched_folders(self, port: int) -> list[Path]: ...
    def backup_place(self, port: int) -> str | None: ...
    def row_counts(self, port: int) -> dict[str, int]: ...
    def dump(self, port: int, into: Path) -> Path: ...
    def try_redis(self, data: Path) -> None: ...


class PostgresTools:
    """PostgreSQL and Redis started by themselves on a spare port, with the clone's passwords."""

    def __init__(self, env: Mapping[str, str | None], log_dir: Path) -> None:
        fields = Settings.model_fields
        self._db = make_url(env.get("DATABASE_URL") or fields["database_url"].default)
        self._redis = make_url(env.get("REDIS_URL") or fields["redis_url"].default)
        self._log_dir = log_dir

    @staticmethod
    def _binary(name: str) -> str:
        found = local_runtime.pg_binary(name) or local_runtime.pinned_pg_binary(name)
        if found is None:
            local_runtime.download_postgres()
            found = local_runtime.pinned_pg_binary(name)
        if found is None:
            raise MoveRefused("The database programs are missing. Connect to the internet.")
        return found

    def _pg_ctl(self, pgdata: Path, *args: str) -> int:
        # No pipes: the server process would inherit them and the call would never return.
        return subprocess.run(
            [self._binary("pg_ctl"), "-D", local_runtime.postgres_path(pgdata), *args],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=600,
        ).returncode

    def running(self, pgdata: Path) -> bool:
        return (pgdata / "PG_VERSION").is_file() and self._pg_ctl(pgdata, "status") == 0

    def stop(self, pgdata: Path) -> None:
        if self._pg_ctl(pgdata, "stop", "-m", "fast", "-w") != 0:
            raise MoveRefused("The database did not stop.")

    @contextlib.contextmanager
    def served(self, pgdata: Path) -> Iterator[int]:
        port = local_setup.choose_port(55432)
        options = f"-p {port} -c listen_addresses=localhost -c log_error_verbosity=terse"
        if os.name != "nt":
            options += " -c unix_socket_directories=''"
        self._log_dir.mkdir(parents=True, exist_ok=True)
        log = self._log_dir / "move-postgres.log"
        if (
            self._pg_ctl(
                pgdata,
                "-o",
                options,
                "-l",
                local_runtime.postgres_path(log),
                "-w",
                "-t",
                "300",
                "start",
            )
            != 0
        ):
            raise MoveRefused(f"The database did not start. See {log}.")
        try:
            yield port
        finally:
            self.stop(pgdata)

    def shut_down(self, pgdata: Path) -> bool:
        done = subprocess.run(
            [self._binary("pg_controldata"), local_runtime.postgres_path(pgdata)],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            env={**os.environ, "LANG": "C", "LC_ALL": "C", "LC_MESSAGES": "C"},
            timeout=60,
        )
        return any(
            line.startswith("Database cluster state:")
            and line.split(":", 1)[1].strip() == "shut down"
            for line in done.stdout.splitlines()
        )

    def _connect(self, port: int) -> Any:
        import psycopg

        return psycopg.connect(
            host="localhost",
            port=port,
            user=self._db.username,
            password=str(self._db.password or ""),
            dbname=self._db.database,
            connect_timeout=30,
        )

    def _tables(self, connection: Any) -> list[str]:
        found = connection.execute(
            "select table_name from information_schema.tables "
            "where table_schema='public' and table_type='BASE TABLE'"
        )
        return sorted(row[0] for row in found)

    def watched_folders(self, port: int) -> list[Path]:
        with self._connect(port) as connection:
            if "watched_roots" not in self._tables(connection):
                return []
            return [Path(r[0]) for r in connection.execute("select root_path from watched_roots")]

    def backup_place(self, port: int) -> str | None:
        """The backup place saved on the Backups page: "" means off, None means never saved."""
        with self._connect(port) as connection:
            if "app_settings" not in self._tables(connection):
                return None
            row = connection.execute(
                "select value from app_settings where key = %s", (BACKUP_TARGET_KEY,)
            ).fetchone()
        return None if row is None else str(row[0] or "").strip()

    def row_counts(self, port: int) -> dict[str, int]:
        from psycopg import sql

        with self._connect(port) as connection:
            count = sql.SQL("select count(*) from {}")
            return {
                table: connection.execute(count.format(sql.Identifier(table))).fetchone()[0]
                for table in self._tables(connection)
            }

    def dump(self, port: int, into: Path) -> Path:
        into.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
        path = into / f"solid_engine_{stamp}{database_copy.UNVERIFIED_SUFFIX}"
        command = [
            self._binary("pg_dump"),
            "-h",
            "localhost",
            "-p",
            str(port),
            "-U",
            str(self._db.username),
            "-d",
            str(self._db.database),
            "--format=custom",
        ]
        env = {**os.environ, "PGPASSWORD": str(self._db.password or "")}
        result = database_copy.dump_and_verify(
            command, env, path, database_copy.UPDATE_COPY_TIMEOUT
        )
        if result["status"] != "ok":
            raise MoveRefused("No verified copy of the database could be made.")
        return Path(result["dump_path"])

    def try_redis(self, data: Path) -> None:
        import redis

        server = local_runtime.redis_server_path() or local_runtime.download_redis()
        port = local_setup.choose_port(56379)
        password = str(self._redis.password or "")
        arguments = [server]
        conf = data / "redis.conf"
        if password:
            escaped = password.replace("\\", "\\\\").replace('"', '\\"')
            local_setup.write_private(conf, f'requirepass "{escaped}"\n')
            arguments.append(conf.name)
        arguments += ["--bind", "127.0.0.1", "--port", str(port), "--appendonly", "yes"]
        arguments += ["--dbfilename", local_runtime.REDIS_DBFILE]
        client = redis.Redis(port=port, password=password or None, socket_timeout=5)
        process = subprocess.Popen(
            arguments,
            cwd=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        try:
            for _ in range(120):
                with contextlib.suppress(redis.ConnectionError, redis.BusyLoadingError):
                    client.ping()
                    break
                if process.poll() is not None:
                    raise MoveRefused("Redis did not start on the copy.")
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=0.5)
            else:
                raise MoveRefused("Redis did not answer on the copy.")
            with contextlib.suppress(redis.ConnectionError):
                client.shutdown()
            process.wait(timeout=60)
        finally:
            client.close()
            conf.unlink(missing_ok=True)  # our own temporary file
            if process.poll() is None:
                process.kill()


# ------------------------------------------------------------------ the move
OFFER = "offer"  # no move, or a cancelled one
CONFIRM = "confirm"  # clicked, but stopped before the clone was marked: ask the person again
RESUME = "resume"
CHECK = "check"  # everything is over: start with nothing working on its own, then ask
LEAVE = "leave"  # one database for both copies: ask before the start that ends cancelling
NORMAL = "normal"
_STEPS = (DUMPING, COPYING, VERIFYING, TRYING)


def leaving_ends_cancel(journal: Journal) -> bool:
    """Both copies point at one database: the check start ends cancelling, so it is asked first."""
    return journal.database == OWN_FOLDER and journal.can_cancel


class Move:
    """One move into ``home``. Holds the clone's lock until it is over, or until ``close``."""

    def __init__(
        self,
        home: Path,
        tools: Callable[[Mapping[str, str | None], Path], Tools] = PostgresTools,
    ) -> None:
        self.home = home.resolve()
        self._make_tools = tools
        self._lock: contextlib.AbstractContextManager[None] | None = None
        self._locked: Path | None = None
        # Set to take a move back while its own thread is in the middle of a step.
        self.cancel_asked = threading.Event()
        # Stored secrets the clone itself could not open either, by name.
        self.unopened_secrets: list[str] = []

    def __enter__(self) -> Move:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._lock is not None:
            self._lock.__exit__(None, None, None)
            self._lock, self._locked = None, None

    def _hold(self, clone: Path) -> None:
        if self._locked != clone:
            self.close()
            lock = move_state.held_lock(clone)
            lock.__enter__()
            self._lock, self._locked = lock, clone

    def journal(self) -> Journal | None:
        return move_state.read_journal(self.home)

    def _to(self, journal: Journal, state: str, **changes: Any) -> Journal:
        journal = replace(journal, state=state, **changes)
        move_state.write_journal(self.home, journal)
        if state in (DONE, CANCELLED):
            # Over: an open lock file would keep Windows from deleting the old copy.
            self.close()
        return journal

    def _layout(self, journal: Journal) -> tuple[Layout, Tools]:
        choices = _load(self.home / CHOICES)
        found = layout(Path(journal.clone), self.home, models=bool(choices.get("models", True)))
        return found, self._make_tools(found.env, self.home / ".solid_logs")

    def at_start(self) -> str:
        """What the installed app is to do, before it starts anything."""
        journal = self.journal()
        if journal is None:
            done = (self.home / FRESH).is_file() or has_database(self.home)
            return NORMAL if done else OFFER
        if journal.state == CANCELLED:
            return OFFER  # whatever is here is a half copy: it is never started on
        clone = Path(journal.clone)
        if journal.state == DONE:
            self._keep_marked(clone)
            return NORMAL
        if not clone.is_dir():
            return RESUME  # moved away, or its drive is off: the move part says so
        self._hold(clone)
        if journal.state == SWITCHED:
            marker = move_state.read_marker(clone)
            if (
                marker is not None
                and marker.state == MOVED
                and Path(marker.destination) == self.home
            ):
                # Cut off between the two writes of accept: the marker said it, so it is so.
                self._to(journal, DONE, can_cancel=False)
                return NORMAL
        if journal.state == MARKING:
            return CONFIRM
        if journal.state != SWITCHED:
            return RESUME
        return LEAVE if leaving_ends_cancel(journal) else CHECK

    def _keep_marked(self, clone: Path) -> None:
        """Mark the old copy again if it lost its marker. The move is over: nothing here may stop
        the app, and a new clone made at the same place is not the old one."""
        name = Path(".solid_runtime") / "instance-id"
        try:
            mine = (self.home / name).read_text(encoding="utf-8").strip()
            if not mine or (clone / name).read_text(encoding="utf-8").strip() != mine:
                return
            try:
                marker = move_state.read_marker(clone)
            except move_state.Unreadable:
                marker = None  # ours to replace
            if marker is None or marker.state != MOVED:
                move_state.write_marker(clone, Marker(MOVED, str(self.home), False))
        except FileNotFoundError:
            return  # the old copy was deleted
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("The old copy could not be marked: %s", type(exc).__name__)

    # -- the person clicked
    def begin(self, clone: Path, *, models: bool = True) -> str:
        clone = clone.resolve()
        journal = self.journal()
        if journal is not None and journal.state not in (MARKING, CANCELLED):
            raise MoveRefused("A move is already under way.")
        if journal is not None and journal.state == MARKING and Path(journal.clone) != clone:
            raise MoveRefused(f"A move from {journal.clone} was begun. Cancel it first.")
        self._check_places(clone, journal)
        self._hold(clone)
        left = local_setup.parts_left_running(clone / ".solid_logs" / local_setup.PIDS_FILE, clone)
        if left:
            raise MoveRefused(
                f"Solid Engine in the old folder is still running ({', '.join(left)}). Stop it."
            )
        self.home.mkdir(parents=True, exist_ok=True)
        if journal is not None and journal.state == CANCELLED:
            self._set_earlier_copy_aside()
        found = layout(clone, self.home, models=models)
        self._check_database(found)
        self._check_space(found, with_dump=True)
        journal = Journal(MARKING, str(clone), found.database)
        move_state.write_journal(self.home, journal)
        move_state.write_whole(self.home / CHOICES, {"models": models})
        move_state.write_marker(clone, Marker(MOVING, str(self.home)))
        self._to(journal, DUMPING)
        return self.run()

    def _check_places(self, clone: Path, journal: Journal | None) -> None:
        if not (clone / "backend" / "app" / "move_state.py").is_file():
            raise MoveRefused("Update the old copy first: it cannot yet stand still for a move.")
        theirs, ours = (
            version.newest_migration(p.name for p in (root / version.MIGRATIONS).glob("*.py"))
            for root in (clone, paths.PROGRAM_DIR)
        )
        if theirs > ours:
            raise MoveRefused(
                "The old copy is newer than this app: its database has steps this app does not "
                "know. Update this app first."
            )
        if _inside(self.home, clone) or _inside(clone, self.home):
            raise MoveRefused("The new folder must be outside the old one.")
        synced_by = cloud_folder_name(self.home, detect_cloud_sync_folders())
        if synced_by:
            raise MoveRefused(f"The new folder cannot be inside a {synced_by} folder.")
        marker = move_state.read_marker(clone)
        if marker is not None and Path(marker.destination) != self.home:
            raise MoveRefused(f"The old copy is already being moved to {marker.destination}.")
        if journal is None and self.home.is_dir():
            if _not_ours(self.home):
                raise MoveRefused("Choose an empty folder.")

    def _check_database(self, found: Layout) -> None:
        """Before anything is marked: there is a database here to move."""
        url = make_url(
            found.env.get("DATABASE_URL") or Settings.model_fields["database_url"].default
        )
        if (url.host or "localhost") not in local_runtime.LOCAL_HOSTS:
            raise MoveRefused(
                "The old copy uses a database on a server of its own, which is not moved."
            )
        if not (found.pgdata / "PG_VERSION").is_file():
            raise MoveRefused(
                f"There is no database in {found.pgdata}. Start the old copy once, then move."
            )

    def _check_space(self, found: Layout, *, with_dump: bool = False) -> None:
        needed = _SPARE_BYTES
        for item in found.items:
            if not item.source.exists():
                continue
            for path, relative in _files(item.source):
                if not path.is_file():
                    continue
                there = item.destination / relative if relative != Path() else item.destination
                # A plain file already copied stays; a database folder is always copied anew.
                if item.fresh or not there.is_file():
                    needed += path.stat().st_size
        if with_dump:
            needed += sum(p.stat().st_size for p, _ in _files(found.pgdata) if p.is_file())
        if shutil.disk_usage(self.home).free < needed:
            raise MoveRefused(f"Not enough free space: about {needed // 1024**2} MB is needed.")

    def _set_earlier_copy_aside(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
        old = [p for p in _not_ours(self.home) if not p.name.startswith("earlier-")]
        if old:
            folder = self.home / f"earlier-{stamp}"
            folder.mkdir()
            for path in old:
                # One by one out of .solid_runtime: the supervisor holds its lock in there.
                destination = folder / path.relative_to(self.home)
                destination.parent.mkdir(exist_ok=True)
                path.rename(destination)

    def start_fresh(self) -> None:
        """Begin with an empty app and do not ask again. A half copy is set aside, not used.

        Also the way out when the old copy of an unfinished move cannot be reached; that copy
        keeps its marker.
        """
        journal = self.journal()
        if journal is not None and journal.state != CANCELLED and Path(journal.clone).is_dir():
            raise MoveRefused("A move is under way. Cancel it first.")
        self.home.mkdir(parents=True, exist_ok=True)
        if journal is not None:
            self.close()
            self._set_earlier_copy_aside()
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
            (self.home / move_state.JOURNAL_NAME).rename(self.home / f"cancelled-move-{stamp}.json")
        move_state.write_whole(self.home / FRESH, {"fresh": True})

    # -- going on
    def run(self) -> str:
        """Take every step that needs no person. Returns the journal's state afterwards."""
        journal = self.journal()
        if journal is None or journal.state not in (*_STEPS, CANCELLING, SWITCHED):
            raise MoveRefused("There is nothing to go on with.")
        clone = Path(journal.clone)
        self._hold(clone)
        if journal.state == SWITCHED:  # copied already: its drive was away, say
            return journal.state if self._still_marked(clone) else self._cancelled(journal)
        while journal.state in (*_STEPS, CANCELLING):
            if self.cancel_asked.is_set() and journal.state in _STEPS and journal.can_cancel:
                journal = self._to(journal, CANCELLING)  # between two steps, never inside one
            if journal.state == CANCELLING:
                move_state.remove_marker(clone)
                return self._to(journal, CANCELLED).state
            if not self._still_marked(clone):
                return self._to(journal, CANCELLED).state
            step = {
                DUMPING: self._dump,
                COPYING: self._copy,
                VERIFYING: self._verify,
                TRYING: self._try,
            }[journal.state]
            journal = step(journal)
        if self.cancel_asked.is_set() and journal.state == SWITCHED and journal.can_cancel:
            self.cancel()  # asked for during the last step
            return CANCELLED
        return journal.state

    def _cancelled(self, journal: Journal) -> str:
        return self._to(journal, CANCELLED).state

    def keep_copy(self) -> None:
        """A finished copy whose old folder cannot be reached: the person keeps the copy.

        The old folder cannot be asked whether it was used since. It is marked as moved again
        if it comes back (``_keep_marked``).
        """
        journal = self.journal()
        if journal is None or journal.state != SWITCHED or Path(journal.clone).is_dir():
            raise MoveRefused(
                "Only a finished copy whose old folder cannot be reached can be kept this way."
            )
        self._to(journal, DONE, can_cancel=False)

    def _still_marked(self, clone: Path) -> bool:
        """A marker that is gone means cancelled: the clone may have run since."""
        marker = move_state.read_marker(clone)
        if marker is not None and Path(marker.destination) != self.home:
            raise MoveRefused(f"The old copy is marked as moving to {marker.destination}.")
        return marker is not None

    def _dump(self, journal: Journal) -> Journal:
        found, tools = self._layout(journal)
        if tools.running(found.pgdata):
            tools.stop(found.pgdata)
        with tools.served(found.pgdata) as port:
            roots = tools.watched_folders(port)
            refusal = None
            if any(self._overlaps(r) for r in roots):
                refusal = "The new folder cannot be in, or hold, a watched folder."
            place = self._backup_place(tools.backup_place(port), found, Path(journal.clone))
            if place is not None and self._overlaps(place):
                refusal = "The new folder cannot be in, or hold, the backup place."
            if refusal is None:
                counts = tools.row_counts(port)
                tools.dump(port, self.home / DUMPS)
        if refusal is not None:
            self.cancel()
            raise MoveRefused(refusal)
        move_state.write_whole(self.home / COUNTS, counts)
        return self._to(journal, COPYING)

    def _overlaps(self, folder: Path) -> bool:
        return _inside(self.home, folder) or _inside(folder, self.home)

    @staticmethod
    def _backup_place(saved: str | None, found: Layout, clone: Path) -> Path | None:
        """The backup folder on this computer, if there is one: the saved setting, else .env."""
        value = saved if saved is not None else (found.env.get("BACKUP_TARGET_DIR") or "").strip()
        if not value:
            return None
        if ":" in value and not re.match(r"^[A-Za-z]:", value) and not value.startswith("/"):
            return None  # a cloud remote
        path = Path(value).expanduser()
        return path if path.is_absolute() else clone / "backend" / path

    def _copy(self, journal: Journal) -> Journal:
        found, tools = self._layout(journal)
        if found.database == COPIED:
            if tools.running(found.pgdata):
                tools.stop(found.pgdata)
            if not tools.shut_down(found.pgdata):
                with tools.served(found.pgdata):
                    pass  # it recovers from a cut while running, and is then stopped properly
            if not tools.shut_down(found.pgdata):
                raise MoveRefused("The database was not shut down properly, so it is not copied.")
        self._check_space(found)
        try:
            for item in found.items:
                copy_item(item)
            if found.env_text is not None:
                env = self.home / ".env"
                local_setup.write_private(env, found.env_text)
                _flush(env)
        except OSError as exc:
            if exc.errno != errno.ENOSPC:
                raise
            raise MoveRefused("The disk is full. The move goes on once there is room.") from exc
        move_state.sync_folder(self.home)
        return self._to(journal, VERIFYING)

    def _verify(self, journal: Journal) -> Journal:
        found, _ = self._layout(journal)
        wrong = [name for item in found.items for name in differences(item)]
        env = self.home / ".env"
        if found.env_text is not None and (
            not env.is_file() or env.read_text(encoding="utf-8") != found.env_text
        ):
            wrong.append(".env")
        if wrong:
            self._to(journal, COPYING)  # copied again; what matches is kept
            raise MoveRefused(f"The copy differs from the original in: {', '.join(wrong[:5])}.")
        return self._to(journal, TRYING)

    def _try(self, journal: Journal) -> Journal:
        found, tools = self._layout(journal)
        if found.database == COPIED:
            import psycopg
            import redis

            counts = _load(self.home / COUNTS)
            trees = {item.destination.name: item.destination for item in found.items if item.fresh}
            try:
                with tools.served(trees["pgdata"]) as port:
                    same = tools.row_counts(port) == counts
                if not same:
                    raise MoveRefused("The copied database does not hold the same number of rows.")
                if trees["redis-data"].is_dir():
                    tools.try_redis(trees["redis-data"])
            except (MoveRefused, OSError, psycopg.Error, redis.RedisError):
                self._to(journal, COPYING)  # the next try copies into a fresh folder
                raise
        self._check_secrets(Path(journal.clone))
        return self._to(journal, SWITCHED)

    def _check_secrets(self, clone: Path) -> None:
        """Every secret the clone can open must open from the copy too."""
        where = Path("backend") / ".solid_cache" / "secrets"

        def opens(folder: Path, name: str) -> bool:
            try:
                return secret_store.read_secret(name, base=folder / where) is not None
            except (OSError, ValueError, secret_store.SecretStoreError):
                return False

        self.unopened_secrets = []
        for path in sorted((self.home / where).glob("*.secret")):
            if opens(self.home, path.stem):
                continue
            if opens(clone, path.stem):
                raise MoveRefused(f"The stored secret {path.stem} cannot be read back.")
            self.unopened_secrets.append(path.stem)
            logger.warning("The stored secret %s cannot be opened in either copy.", path.stem)

    # -- the check start and after
    def before_check_start(self) -> bool:
        """Call before the first start on the new folder. False: it was cancelled meanwhile."""
        journal = self.journal()
        if journal is None or journal.state != SWITCHED:
            raise MoveRefused("There is no check start to make.")
        clone = Path(journal.clone)
        self._hold(clone)
        if not self._still_marked(clone):
            self._to(journal, CANCELLED)
            return False
        if journal.database == OWN_FOLDER:
            # The start may write to the one database both copies point at: no way back from here.
            move_state.write_marker(clone, Marker(MOVING, str(self.home), False))
            self._to(journal, SWITCHED, can_cancel=False)
        return True

    def accept(self) -> None:
        journal = self.journal()
        if journal is None or journal.state != SWITCHED:
            raise MoveRefused("There is nothing to accept.")
        clone = Path(journal.clone)
        self._hold(clone)
        if not self._still_marked(clone):
            self._to(journal, CANCELLED)
            raise MoveRefused("The move was cancelled in the old copy.")
        # The marker first: a cut between the two leaves a clone that no longer starts.
        move_state.write_marker(clone, Marker(MOVED, str(self.home), False))
        self._to(journal, DONE, can_cancel=False)

    def cancel(self) -> None:
        journal = self.journal()
        if journal is None or journal.state == CANCELLED:
            return
        clone = Path(journal.clone)
        self._hold(clone)
        marker = move_state.read_marker(clone)
        final = marker is not None and (marker.state == MOVED or not marker.can_cancel)
        if journal.state == DONE or not journal.can_cancel or final:
            raise MoveRefused("This move can no longer be taken back.")
        journal = self._to(journal, CANCELLING)
        move_state.remove_marker(clone)
        self._to(journal, CANCELLED)

    def left_behind(self) -> tuple[Path, int]:
        """After a cancel: where the copy is, which holds the database and secrets, and its size."""
        size = sum(p.stat().st_size for p in self.home.rglob("*") if p.is_file())
        return self.home, size
