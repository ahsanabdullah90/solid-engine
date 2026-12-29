"""Moving a clone's data into a folder of its own: every step, cut off and taken up again."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest

from app import move_state
from app.services import folder_move, local_runtime, root_marker, secret_store
from app.services.folder_move import Move, MoveRefused

PASSWORD = "made-up-password"


class PowerCut(Exception):
    pass


class FakeTools:
    """Stands for PostgreSQL and Redis. Like the real one, it changes files when it runs."""

    watched: ClassVar[list[Path]] = []
    backups: ClassVar[list[str]] = []
    rows: ClassVar[list[dict[str, int]]] = []
    served_at: ClassVar[list[Path]] = []
    cut_while_serving: ClassVar[Path | None] = None

    def __init__(self, env: Any, log_dir: Path) -> None:
        self.env = env

    def running(self, pgdata: Path) -> bool:
        return False

    def stop(self, pgdata: Path) -> None:
        pass

    @contextlib.contextmanager
    def served(self, pgdata: Path) -> Iterator[int]:
        FakeTools.served_at.append(pgdata)
        with (pgdata / "global" / "pg_control").open("a") as control:
            control.write("started\n")
        if FakeTools.cut_while_serving == pgdata:
            FakeTools.cut_while_serving = None
            raise PowerCut
        yield 1

    def shut_down(self, pgdata: Path) -> bool:
        return True

    def watched_folders(self, port: int) -> list[Path]:
        return FakeTools.watched

    def backup_place(self, port: int) -> str | None:
        return FakeTools.backups[0] if FakeTools.backups else None

    def row_counts(self, port: int) -> dict[str, int]:
        return FakeTools.rows.pop(0) if FakeTools.rows else {"assets": 3}

    def dump(self, port: int, into: Path) -> Path:
        into.mkdir(parents=True, exist_ok=True)
        (into / "solid_engine_1.dump").write_bytes(b"dump")
        return into / "solid_engine_1.dump"

    def try_redis(self, data: Path) -> None:
        pass


@pytest.fixture(autouse=True)
def _fresh_tools() -> None:
    FakeTools.watched, FakeTools.rows, FakeTools.served_at = [], [], []
    FakeTools.backups = []
    FakeTools.cut_while_serving = None


def put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_clone(tmp_path: Path, env: str = "") -> Path:
    clone = tmp_path / "clone"
    put(clone / "backend" / "app" / "move_state.py", "# the clone knows markers\n")
    runtime = clone / ".solid_runtime"
    put(runtime / "pgdata" / "PG_VERSION", "16\n")
    put(runtime / "pgdata" / "global" / "pg_control", "control\n")
    put(runtime / "pgdata" / "base" / "1" / "100", "rows\n")
    (runtime / "pgdata" / "pg_notify").mkdir()
    put(runtime / "redis-data" / "appendonlydir" / "a.aof", "queue\n")
    put(runtime / "instance-id", "abc\n")
    put(runtime / "generated-password", "")
    put(runtime / "postgres" / "big-program", "not data\n")
    secret_store.store_secret(
        "restic_password", PASSWORD, base=clone / "backend" / ".solid_cache" / "secrets"
    )
    put(clone / ".solid_cache" / "thumbnails" / "a.png", "thumbnail")
    put(clone / ".solid_models" / "huggingface" / "model.bin", "model")
    put(clone / ".env", f"# a comment\nDATABASE_URL=postgresql://u:{PASSWORD}@localhost/d\n{env}")
    return clone


def snapshot(folder: Path) -> dict[str, str]:
    """Every file of the clone but the move's own, with what it holds."""
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and not p.name.startswith(".solid_moving")
    }


def at_most_one_may_work(clone: Path, home: Path) -> None:
    journal = move_state.read_journal(home) if home.is_dir() else None
    home_works = journal is not None and move_state.unfinished_move(home) is None
    assert not (home_works and move_state.clone_refusal(clone) is None)


def test_everything_is_copied_and_the_clone_is_left_as_it_was(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    before = snapshot(clone)

    with Move(home, FakeTools) as move:
        assert move.at_start() == folder_move.OFFER
        assert move.begin(clone) == move_state.SWITCHED
        assert move.at_start() == folder_move.CHECK
        at_most_one_may_work(clone, home)
        assert move.before_check_start()
        move.accept()
        assert move.at_start() == folder_move.NORMAL

    after = snapshot(clone)
    # The stand-in database writes when the clone's own is started for the dump, nothing else.
    changed = {name for name in before if before[name] != after.get(name)}
    assert changed == {".solid_runtime/pgdata/global/pg_control"}
    assert set(after) == set(before)
    assert "has moved to" in move_state.clone_refusal(clone)
    assert move_state.unfinished_move(home) is None

    for name in (
        ".solid_runtime/pgdata/base/1/100",
        ".solid_runtime/redis-data/appendonlydir/a.aof",
        ".solid_runtime/instance-id",
        ".solid_runtime/generated-password",
        ".solid_cache/thumbnails/a.png",
        ".solid_models/huggingface/model.bin",
    ):
        assert (home / name).is_file(), name
    assert (home / ".solid_runtime" / "pgdata" / "pg_notify").is_dir()  # empty, and needed
    assert not (home / ".solid_runtime" / "postgres").exists()
    secrets = home / "backend" / ".solid_cache" / "secrets"
    assert secret_store.read_secret("restic_password", base=secrets) == PASSWORD
    assert (home / ".env").read_text(encoding="utf-8") == (clone / ".env").read_text(
        encoding="utf-8"
    )


def test_settings_that_point_into_the_clone_point_into_the_new_folder(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere" / "key.txt"
    put(outside, "key")
    clone = make_clone(tmp_path)
    home = tmp_path / "home"
    put(
        clone / ".env",
        f"MODELS_DIR={clone / 'my models'}\n"
        "THUMBNAIL_CACHE_DIR=../thumbs\n"
        f"AGE_IDENTITY_FILE={outside}\n"
        "RESTIC_PASSWORD_FILE=../../elsewhere/key.txt\n"
        "OTHER=../stays\n",
    )
    put(clone / "my models" / "m.bin", "model")
    put(clone / "thumbs" / "t.png", "thumbnail")
    put(clone / "backend" / "gdrive_token.json", "{}")

    found = folder_move.layout(clone, home)
    for item in found.items:
        folder_move.copy_item(item)
    values = dict(line.split("=", 1) for line in found.env_text.splitlines())

    assert values["MODELS_DIR"] == f"'{(home / 'my models').as_posix()}'"
    assert values["THUMBNAIL_CACHE_DIR"] == f"'{(home / 'thumbs').as_posix()}'"
    assert values["AGE_IDENTITY_FILE"] == str(outside)  # outside already: the line is untouched
    assert values["RESTIC_PASSWORD_FILE"] == f"'{outside.as_posix()}'"  # meaning unchanged
    assert values["GDRIVE_OAUTH_TOKEN_PATH"].endswith("backend/gdrive_token.json'")
    assert values["OTHER"] == "../stays"
    for name in ("my models/m.bin", "thumbs/t.png", "backend/gdrive_token.json"):
        assert (home / name).is_file(), name
    without = folder_move.layout(clone, home, models=False)
    assert not any(item.source.name == "my models" for item in without.items)


def _cut_at(monkeypatch: pytest.MonkeyPatch, wanted: int) -> list[int]:
    """Stop the power just before the nth thing that is written."""
    count = [0]

    def counted(module: Any, name: str) -> None:
        real = getattr(module, name)

        def write(*args: Any, **kwargs: Any) -> Any:
            count[0] += 1
            if count[0] == wanted:
                raise PowerCut
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, write)

    counted(move_state, "write_whole")  # the journal, the marker and the move's notes
    counted(move_state, "remove_marker")
    counted(folder_move, "_copy_file")
    return count


def _go_on(home: Path, clone: Path, cancel: bool) -> None:
    """What the installed app does at its next start."""
    with Move(home, FakeTools) as move:
        step = move.at_start()
        at_most_one_may_work(clone, home)
        if cancel and step != folder_move.NORMAL:
            move.cancel()
            return
        if step in (folder_move.OFFER, folder_move.CONFIRM):
            step_after = move.begin(clone)  # the person clicks again
            assert step_after in (move_state.SWITCHED, move_state.CANCELLED)
        elif step == folder_move.RESUME:
            move.run()
        if move.at_start() == folder_move.CHECK and move.before_check_start():
            move.accept()


@pytest.mark.parametrize("cancel", [False, True])
def test_a_cut_at_any_write_is_taken_up_or_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    cuts = 0
    for wanted in range(1, 200):
        base = tmp_path / str(wanted)
        clone, home = make_clone(base), base / "home"
        with monkeypatch.context() as patched:
            _cut_at(patched, wanted)
            move = Move(home, FakeTools)
            try:
                move.begin(clone)
                move.before_check_start()
                move.accept()
                finished = True
            except PowerCut:
                finished = False
            move.close()
        if finished:
            break
        cuts += 1
        at_most_one_may_work(clone, home)
        _go_on(home, clone, cancel)
        at_most_one_may_work(clone, home)
        journal = move_state.read_journal(home) if home.is_dir() else None
        if cancel and (journal is None or journal.state != move_state.DONE):
            assert move_state.clone_refusal(clone) is None, wanted
        else:
            assert journal is not None and journal.state == move_state.DONE, wanted
        shutil.rmtree(base)  # a test folder of this test's own
    assert cuts > 15  # the journal's states, the marker and each file


def test_a_cut_while_the_copy_is_tried_tries_again_without_comparing(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    FakeTools.cut_while_serving = home.resolve() / ".solid_runtime" / "pgdata"
    with Move(home, FakeTools) as move, pytest.raises(PowerCut):
        move.begin(clone)
    assert move_state.read_journal(home).state == move_state.TRYING

    with Move(home, FakeTools) as move:
        assert move.run() == move_state.SWITCHED


def test_rows_that_differ_send_it_back_to_copy_into_a_fresh_folder(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    FakeTools.rows = [{"assets": 3}, {"assets": 2}]
    with Move(home, FakeTools) as move:
        with pytest.raises(MoveRefused, match="rows"):
            move.begin(clone)
        assert move.journal().state == move_state.COPYING
        assert move.run() == move_state.SWITCHED
    runtime = home / ".solid_runtime"
    assert list(runtime.glob("pgdata.half-*"))  # kept, under its own name
    assert (runtime / "pgdata" / "base" / "1" / "100").is_file()


def test_a_copy_that_differs_is_named_not_started_and_copied_again(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        FakeTools.cut_while_serving = home.resolve() / ".solid_runtime" / "pgdata"
        with pytest.raises(PowerCut):
            move.begin(clone)
        move_state.write_journal(home, move_state.Journal(move_state.VERIFYING, str(clone)))
        served = len(FakeTools.served_at)
        put(home / ".solid_cache" / "thumbnails" / "a.png", "changed")
        with pytest.raises(MoveRefused, match=r"a\.png"):
            move.run()
        assert move.journal().state == move_state.COPYING
        assert len(FakeTools.served_at) == served  # nothing was started to find out
        assert move.run() == move_state.SWITCHED
    assert (home / ".solid_cache" / "thumbnails" / "a.png").read_text() == "thumbnail"


def test_a_marker_taken_away_at_the_last_moment_is_a_cancel(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        move.begin(clone)
        move_state.remove_marker(clone)
        with pytest.raises(MoveRefused, match="cancelled"):
            move.accept()
        assert move.journal().state == move_state.CANCELLED
        assert move.at_start() == folder_move.OFFER
    assert move_state.clone_refusal(clone) is None
    assert move_state.unfinished_move(home) is not None
    folder, size = Move(home, FakeTools).left_behind()
    assert folder == home.resolve() and size > 0


def test_a_move_cancelled_earlier_starts_again_beside_the_old_copy(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        move.begin(clone)
        move.cancel()
        with move_state.held_lock(clone):  # a cancelled move lets go too
            pass
        assert move.begin(clone) == move_state.SWITCHED
    (earlier,) = home.glob("earlier-*")
    assert (earlier / ".solid_runtime" / "pgdata" / "base" / "1" / "100").is_file()


def test_the_clone_cannot_cancel_while_the_move_is_running(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        move.begin(clone)
        with pytest.raises(move_state.MoveBusy):
            move_state.cancel_from_clone(clone)
    assert "cancelled" in move_state.cancel_from_clone(clone)
    with Move(home, FakeTools) as move:
        assert move.before_check_start() is False
        assert move.at_start() == folder_move.OFFER


def test_a_marker_lost_after_the_move_is_written_again(tmp_path: Path) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        move.begin(clone)
        move.accept()
        with move_state.held_lock(clone):  # a finished move lets go: Windows could not delete it
            pass
        move_state.remove_marker(clone)
        assert move.at_start() == folder_move.NORMAL
        assert move_state.read_marker(clone).state == move_state.MOVED
        shutil.rmtree(clone)  # the person deletes the old copy (this test's own folder)
        assert move.at_start() == folder_move.NORMAL
    assert not clone.exists()


def test_a_database_in_its_own_folder_is_not_copied_and_has_no_way_back_once_used(
    tmp_path: Path,
) -> None:
    data = tmp_path / "database"
    clone, home = make_clone(tmp_path, f"DATA_DIR={data}\n"), tmp_path / "home"
    shutil.move(clone / ".solid_runtime" / "pgdata", data / "pgdata")
    with Move(home, FakeTools) as move:
        assert move.begin(clone) == move_state.SWITCHED
        assert move.journal().database == move_state.OWN_FOLDER
        assert FakeTools.served_at == [data.resolve() / "pgdata"]  # only for the verified copy
        assert move.journal().can_cancel
        assert move.before_check_start()
        with pytest.raises(MoveRefused, match="no longer"):
            move.cancel()
    assert not (home / ".solid_runtime" / "pgdata").exists()
    assert (home / folder_move.DUMPS / "solid_engine_1.dump").is_file()
    with pytest.raises(move_state.CannotCancel):
        move_state.cancel_from_clone(clone)


@pytest.mark.parametrize("problem", ["inside", "not-empty", "old-clone", "watched"])
def test_a_place_that_will_not_do_leaves_the_clone_free(tmp_path: Path, problem: str) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    if problem == "inside":
        home = clone / "data"
    elif problem == "not-empty":
        put(home / "something.txt", "mine")
    elif problem == "old-clone":
        (clone / "backend" / "app" / "move_state.py").unlink()
    else:
        FakeTools.watched = [tmp_path]
    with Move(home, FakeTools) as move, pytest.raises(MoveRefused):
        move.begin(clone)

    assert move_state.clone_refusal(clone) is None
    if problem == "not-empty":
        assert (home / "something.txt").read_text(encoding="utf-8") == "mine"


def _program(name: str) -> str | None:
    found = sorted(Path("/usr/lib/postgresql").glob(f"*/bin/{name}"))
    return str(found[-1]) if found else shutil.which(name)


@pytest.mark.skipif(
    not (_program("initdb") and shutil.which("redis-server"))
    or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="Needs PostgreSQL and Redis programs, and a user that is not root.",
)
def test_with_real_postgres_and_redis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    monkeypatch.setattr(folder_move.PostgresTools, "_binary", staticmethod(_program))
    monkeypatch.setattr(local_runtime, "redis_server_path", lambda: shutil.which("redis-server"))
    clone, home = make_clone(tmp_path), tmp_path / "home"
    runtime = clone / ".solid_runtime"
    shutil.rmtree(runtime / "pgdata")  # the made-up one of make_clone, in the test's own folder
    shutil.rmtree(runtime / "redis-data")
    (runtime / "redis-data").mkdir()
    env = {"DATABASE_URL": f"postgresql://u:{PASSWORD}@localhost/d"}
    pwfile = put(tmp_path / "pw", PASSWORD)
    subprocess.run(
        [
            _program("initdb"),
            *("-D", str(runtime / "pgdata"), "-U", "u", f"--pwfile={pwfile}"),
            *("-A", "scram-sha-256", "-E", "UTF8"),
        ],
        check=True,
        capture_output=True,
    )
    tools = folder_move.PostgresTools(env, tmp_path / "logs")

    def connect(port: int, database: str) -> psycopg.Connection:
        return psycopg.connect(
            f"host=localhost port={port} user=u password={PASSWORD} dbname={database}",
            autocommit=True,
        )

    with tools.served(runtime / "pgdata") as port:
        with connect(port, "postgres") as db:
            db.execute("create database d")
        with connect(port, "d") as db:
            db.execute("create table watched_roots (root_path text)")
            db.execute("create table assets (name text)")
            db.execute("insert into assets values ('a'), ('b')")
            db.execute("create table app_settings (key text primary key, value jsonb)")
            db.execute("""insert into app_settings values ('backup_target_dir', '"x:y"')""")

    with Move(home) as move:
        assert move.begin(clone) == move_state.SWITCHED
        assert move.before_check_start()
        move.accept()

    (dump,) = (home / folder_move.DUMPS).glob("*.dump")
    assert dump.stat().st_size > 0 and not dump.name.endswith(".unverified.dump")
    moved = home / ".solid_runtime" / "pgdata"
    assert not tools.running(moved) and not tools.running(runtime / "pgdata")
    with tools.served(moved) as port, connect(port, "d") as db:
        assert db.execute("select count(*) from assets").fetchone()[0] == 2
        assert tools.backup_place(port) == "x:y"


def test_watched_folders_are_still_recognised_from_the_new_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    watched = tmp_path / "photos"
    watched.mkdir()
    monkeypatch.setattr(secret_store, "SECRETS_DIR", clone / "backend" / ".solid_cache" / "secrets")
    root_marker.write_marker(watched, "root-1")

    with Move(home, FakeTools) as move:
        move.begin(clone)
    monkeypatch.setattr(secret_store, "SECRETS_DIR", home / "backend" / ".solid_cache" / "secrets")

    assert root_marker.check_marker(watched, "root-1") == "ok"


def _secret(folder: Path, name: str) -> Path:
    return folder / "backend" / ".solid_cache" / "secrets" / f"{name}.secret"


@pytest.mark.parametrize("clone_opens_it", [False, True])
def test_only_a_secret_the_clone_could_open_stops_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clone_opens_it: bool
) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    real = secret_store.read_secret

    def read(name: str, *, base: Path | None = None) -> str | None:
        if base.is_relative_to(home.resolve()) or not clone_opens_it:
            raise secret_store.SecretStoreError("made by another account")
        return real(name, base=base)

    monkeypatch.setattr(secret_store, "read_secret", read)
    with Move(home, FakeTools) as move:
        if clone_opens_it:
            with pytest.raises(MoveRefused, match="restic_password"):
                move.begin(clone)
        else:
            assert move.begin(clone) == move_state.SWITCHED
            assert move.unopened_secrets == ["restic_password"]


@pytest.mark.parametrize("problem", ["server", "no-database"])
def test_without_a_database_of_its_own_nothing_is_marked(tmp_path: Path, problem: str) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    if problem == "server":
        put(clone / ".env", "DATABASE_URL=postgresql://u:p@db.example.test/d\n")
    else:
        (clone / ".solid_runtime" / "pgdata" / "PG_VERSION").unlink()
    with Move(home, FakeTools) as move, pytest.raises(MoveRefused, match="database"):
        move.begin(clone)
    assert move_state.read_marker(clone) is None and move_state.read_journal(home) is None


@pytest.mark.parametrize("saved_in", ["database", "env"])
def test_the_backup_place_is_not_the_new_folder(tmp_path: Path, saved_in: str) -> None:
    env = "" if saved_in == "database" else f"BACKUP_TARGET_DIR={tmp_path / 'home'}\n"
    clone, home = make_clone(tmp_path, env), tmp_path / "home"
    if saved_in == "database":
        FakeTools.backups = [str(tmp_path)]
    with Move(home, FakeTools) as move, pytest.raises(MoveRefused, match="backup place"):
        move.begin(clone)
    assert move_state.clone_refusal(clone) is None


@pytest.mark.parametrize("saved", ["gdrive:Backups", ""])
def test_a_cloud_or_switched_off_backup_place_is_no_folder(tmp_path: Path, saved: str) -> None:
    clone = make_clone(tmp_path, f"BACKUP_TARGET_DIR={tmp_path}\n")
    FakeTools.backups = [saved]
    with Move(tmp_path / "home", FakeTools) as move:
        assert move.begin(clone) == move_state.SWITCHED


def test_another_clone_is_refused_until_the_first_move_is_cancelled(tmp_path: Path) -> None:
    first, home = make_clone(tmp_path / "one"), tmp_path / "home"
    second = make_clone(tmp_path / "two")
    home.mkdir()
    move_state.write_journal(home, move_state.Journal(move_state.MARKING, str(first)))
    move_state.write_marker(first, move_state.Marker(move_state.MOVING, str(home.resolve())))
    with Move(home, FakeTools) as move:
        with pytest.raises(MoveRefused, match="Cancel it first"):
            move.begin(second)
        move.cancel()
        assert move_state.clone_refusal(first) is None
        assert move.begin(second) == move_state.SWITCHED
        with pytest.raises(move_state.MoveBusy):  # the lock is the second clone's now
            move_state.cancel_from_clone(second)
        move_state.cancel_from_clone(first)


@pytest.mark.parametrize("problem", ["unreadable", "read-only", "another-clone", "gone"])
def test_a_finished_move_is_never_stopped_by_the_old_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    with Move(home, FakeTools) as move:
        move.begin(clone)
        move.accept()
    marker = clone / move_state.MARKER_NAME
    if problem == "unreadable":
        marker.write_text("{", encoding="utf-8")
    elif problem == "read-only":
        marker.unlink()

        def refuse(*_: Any) -> None:
            raise PermissionError("read-only")

        monkeypatch.setattr(move_state, "write_marker", refuse)
    elif problem == "another-clone":
        marker.unlink()
        put(clone / ".solid_runtime" / "instance-id", "a-fresh-clone\n")
    else:
        shutil.rmtree(clone)  # this test's own folder

    assert Move(home, FakeTools).at_start() == folder_move.NORMAL

    if problem == "unreadable":
        assert move_state.read_marker(clone).state == move_state.MOVED
    elif problem == "another-clone":
        assert not marker.exists()


def test_a_full_disk_says_so_and_the_move_goes_on_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"

    def full(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with Move(home, FakeTools) as move:
        with monkeypatch.context() as patched:
            patched.setattr(folder_move, "_copy_file", full)
            with pytest.raises(MoveRefused, match="disk is full"):
                move.begin(clone)
        assert move.journal().state == move_state.COPYING
        with monkeypatch.context() as patched:
            patched.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1, 1, 0))
            with pytest.raises(MoveRefused, match="free space"):
                move.run()
        assert move.run() == move_state.SWITCHED


def test_the_installed_apps_own_logs_do_not_count_as_something_in_the_folder(
    tmp_path: Path,
) -> None:
    clone, home = make_clone(tmp_path), tmp_path / "home"
    log = put(home / ".solid_logs" / "app.log", "open")
    with Move(home, FakeTools) as move:
        move.begin(clone)
        move.cancel()
        move.begin(clone)
    assert log.is_file()
