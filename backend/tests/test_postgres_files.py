"""The pinned database files: what is downloaded and unpacked, and how an older folder switches."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from app.config import settings
from app.services import data_move, local_runtime, local_setup

PREFIX = "pixeltable_pgserver/pginstall/"
EXE = ".exe" if sys.platform == "win32" else ""


def archive(*extra: str) -> bytes:
    """A small stand-in for the pinned archive, with files the app runs and files it does not."""
    members = [
        f"{PREFIX}bin/postgres{EXE}",
        f"{PREFIX}bin/pg_ctl{EXE}",
        f"{PREFIX}bin/psql{EXE}",
        f"{PREFIX}include/postgresql/a.h",
        f"{PREFIX}lib/libpq.a",
        f"{PREFIX}lib/postgresql/vector.so",
        f"{PREFIX}lib/postgresql/plpgsql.so",
        f"{PREFIX}share/postgresql/extension/vector.control",
        f"{PREFIX}share/postgresql/postgres.bki",
        "pixeltable_pgserver.libs/libpq-abc.so.5.16",
        "pixeltable_pgserver.libs/libpq-def.so.5.18",
        "pixeltable_pgserver.libs/libreadline-abc.so.7.0",
        "pixeltable_pgserver/pginstall18/bin/postgres",
        "pixeltable_pgserver/postgres_server.py",
        *extra,
    ]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100755 << 16
            zf.writestr(info, name)
    return out.getvalue()


def pack() -> bytes:
    """A stand-in for our own pgvector build."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name in (
            "lib/postgresql/vector.so",
            "share/postgresql/extension/vector.control",
            "LICENSE",
            "bin/extra",
        ):
            zf.writestr(name, "ours")
    return out.getvalue()


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(local_runtime, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(local_setup, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "data_dir", "")
    monkeypatch.setattr(settings, "db_files", "")

    def offline(*_args: object, **_kwargs: object) -> None:
        raise OSError("no network in tests")

    monkeypatch.setattr(local_runtime.urllib.request, "urlopen", offline)
    return tmp_path


def serve(monkeypatch: pytest.MonkeyPatch, content: bytes, *, pinned: bytes | None = None) -> list:
    """Pretend the download hosts hold `content` and our pgvector; the server's pin describes
    `pinned` (default: the same as `content`)."""
    described = content if pinned is None else pinned
    ours = pack()
    asked: list[str] = []

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        asked.append(url)
        return io.BytesIO(ours if url.endswith("pack.zip") else content)

    key = local_runtime._platform_key()
    server_pin = ("a/b.whl", hashlib.sha256(described).hexdigest(), len(described))
    vector_pin = ("https://example.invalid/pack.zip", hashlib.sha256(ours).hexdigest(), len(ours))
    monkeypatch.setitem(local_runtime.PG_ARCHIVES, key, server_pin)
    monkeypatch.setitem(local_runtime.PGVECTOR_ARCHIVES, key, vector_pin)
    monkeypatch.setattr(local_runtime.urllib.request, "urlopen", urlopen)
    return asked


def unpacked(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def test_only_what_the_app_runs_is_unpacked(runtime: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = serve(monkeypatch, archive())

    folder = local_runtime.download_postgres()

    assert unpacked(folder) == {
        f"{PREFIX}bin/postgres{EXE}",
        f"{PREFIX}bin/pg_ctl{EXE}",
        f"{PREFIX}lib/postgresql/plpgsql.so",
        f"{PREFIX}share/postgresql/postgres.bki",
        "pixeltable_pgserver.libs/libpq-abc.so.5.16",
        f"{PREFIX}lib/postgresql/vector.so",
        f"{PREFIX}share/postgresql/extension/vector.control",
        f"{PREFIX}LICENSE",
    }
    for name in ("lib/postgresql/vector.so", "share/postgresql/extension/vector.control"):
        assert (folder / PREFIX / name).read_text(encoding="utf-8") == "ours"  # never the wheel's
    assert local_runtime.pinned_pg_binary("pg_ctl") == str(folder / PREFIX / "bin" / f"pg_ctl{EXE}")
    assert sorted(p.name for p in folder.parent.iterdir()) == [folder.name]
    local_runtime.download_postgres()
    assert len(asked) == 2


@pytest.mark.parametrize("damage", ["changed", "shorter", "longer"])
def test_a_download_that_does_not_match_the_pin_is_refused(
    runtime: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    good = archive()
    bad = {"changed": good[:-1] + b"?", "shorter": good[:-9], "longer": good + b"more"}[damage]
    serve(monkeypatch, bad, pinned=good)

    with pytest.raises(local_runtime.LocalRuntimeError, match="fingerprint"):
        local_runtime.download_postgres()

    assert list(local_runtime.pg_files_dir().parent.iterdir()) == []


def test_a_damaged_archive_or_a_held_folder_is_reported(
    runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(monkeypatch, b"not a zip file")
    with pytest.raises(local_runtime.LocalRuntimeError, match="could not be unpacked"):
        local_runtime.download_postgres()

    serve(monkeypatch, archive())
    rename = Path.rename

    def held(self: Path, target: Path) -> Path:
        raise PermissionError("in use by another program")

    monkeypatch.setattr(Path, "rename", held)
    with pytest.raises(local_runtime.LocalRuntimeError, match="in use by another program"):
        local_runtime.download_postgres()
    assert not local_runtime.pg_files_dir().exists()

    monkeypatch.setattr(Path, "rename", rename)
    local_runtime.download_postgres()
    assert local_runtime.pinned_pg_binary("pg_ctl")


def test_a_half_unpacked_folder_is_never_used(
    runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    final = local_runtime.pg_files_dir()
    half = final.with_name(final.name + ".unpacking") / PREFIX / "bin"
    half.mkdir(parents=True)
    (half / f"pg_ctl{EXE}").write_text("half", encoding="utf-8")
    assert local_runtime.pinned_pg_binary("pg_ctl") is None
    serve(monkeypatch, archive())

    local_runtime.download_postgres()

    assert (final / PREFIX / "bin" / f"pg_ctl{EXE}").read_text(encoding="utf-8") != "half"


def test_a_path_that_leaves_the_folder_is_refused(
    runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(monkeypatch, archive(f"{PREFIX}bin/../../../../escaped"))

    with pytest.raises(local_runtime.LocalRuntimeError, match="should not"):
        local_runtime.download_postgres()

    assert not local_runtime.pg_files_dir().exists()
    assert not list(runtime.rglob("escaped"))


# ------------------------------------------------------------------ switching an older folder
class Folder:
    """A database folder made before the pinned files, and stand-ins for the programs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.running = False
        self.starts = 0
        self.stops = 0
        self.old_installed = True
        self.downloaded = False
        self.start_fails = False
        self.pgdata = local_runtime.pgdata_dir()
        (self.pgdata / "base").mkdir(parents=True)
        (self.pgdata / "pg_notify").mkdir()  # PostgreSQL needs its empty folders too
        (self.pgdata / "PG_VERSION").write_text("16", encoding="utf-8")
        (self.pgdata / "base" / "1").write_bytes(b"rows")
        monkeypatch.setattr(local_runtime, "download_postgres", self.download)
        monkeypatch.setattr(local_runtime, "pinned_files_available", lambda: True)
        monkeypatch.setattr(local_runtime, "pinned_pg_binary", self.pinned)
        monkeypatch.setattr(local_runtime, "pgserver_binary", self.old)
        monkeypatch.setattr(local_runtime, "_pg_ctl", self.pg_ctl)
        monkeypatch.setattr(local_runtime, "_ensure_database", self.ensure)
        monkeypatch.setattr(local_runtime.local_setup, "port_is_free", lambda _port: True)

    def download(self) -> None:
        self.downloaded = True

    def pinned(self, name: str) -> str | None:
        return f"pinned/{name}" if self.downloaded else None

    def old(self, name: str) -> str | None:
        return f"old/{name}" if self.old_installed else None

    def pg_ctl(self, *args: str) -> int:
        if args[0] == "status":
            return 0 if self.running else 3
        if "stop" in args:
            self.stops, self.running = self.stops + 1, False
            return 0
        self.starts += 1
        return 1 if self.start_fails else 0

    async def ensure(self) -> None:
        return None

    def copies(self) -> list[str]:
        return sorted(p.name for p in local_runtime.data_root().glob("pgdata.*"))


@pytest.fixture
def old_folder(runtime: Path, monkeypatch: pytest.MonkeyPatch) -> Folder:
    return Folder(monkeypatch)


def test_the_folder_is_copied_once_before_the_new_files_open_it(old_folder: Folder) -> None:
    assert local_runtime.pg_binary("pg_dump") == "old/pg_dump"

    local_runtime.start_postgres()
    local_runtime.start_postgres()

    copy = local_runtime.data_root() / "pgdata.before-4a"
    assert old_folder.copies() == ["pgdata.before-4a"]
    assert (copy / "base" / "1").read_bytes() == b"rows"
    assert (copy / "pg_notify").is_dir()
    assert not (copy / local_runtime.SWITCH_RECORD).exists()
    record = json.loads((old_folder.pgdata / local_runtime.SWITCH_RECORD).read_text("utf-8"))
    assert record["copy"] == str(copy)
    assert local_runtime.pg_binary("pg_dump") == "pinned/pg_dump"
    assert local_runtime.database_copy_folders() == [copy]


def test_a_path_with_other_letters_is_written_by_its_short_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "zo\u00eb"
    folder.mkdir()
    monkeypatch.setattr(local_runtime, "IS_WINDOWS", True)
    monkeypatch.setattr(local_runtime, "_short_name", lambda path: str(tmp_path / "ZO0432~1"))

    written = local_runtime.postgres_path(folder / "data" / "pg")

    assert written == str(tmp_path / "ZO0432~1" / "data" / "pg")  # what is not made yet stays
    assert local_runtime.postgres_path(tmp_path / "plain") == str(tmp_path / "plain")


def test_a_drive_without_short_names_keeps_the_long_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "zo\u00eb"
    folder.mkdir()
    monkeypatch.setattr(local_runtime, "IS_WINDOWS", True)
    monkeypatch.setattr(local_runtime, "_short_name", str)

    assert local_runtime.postgres_path(folder) == str(folder)


@pytest.mark.skipif(sys.platform != "win32", reason="Short names are Windows'.")
def test_windows_gives_english_short_names(tmp_path: Path) -> None:
    folder = tmp_path / "zo\u00eb ali"
    folder.mkdir()
    written = local_runtime.postgres_path(folder)
    if not written.isascii():
        pytest.skip("This drive keeps no short names.")

    assert Path(written).samefile(folder)


@pytest.mark.skipif(sys.platform != "win32", reason="Short names are Windows'.")
def test_another_copys_database_is_recognised_by_its_short_path(tmp_path: Path) -> None:
    folder = tmp_path / "zo\u00eb ali" / ".solid_runtime" / "pgdata"
    folder.mkdir(parents=True)
    short = local_runtime._short_name(folder)
    if not short or Path(short).parent.name == ".solid_runtime":
        assert not os.environ.get("CI"), "the runner's drive is expected to keep short names"
        pytest.skip("This drive keeps no short names.")

    assert local_runtime._in_a_copys_runtime_folder(short)
    assert not local_runtime._in_a_copys_runtime_folder(str(folder.parent))


@pytest.mark.skipif(sys.platform != "win32", reason="Only Windows hands names over this way.")
@pytest.mark.parametrize("name", ["zo\u00eb", "\U00010348"])
def test_a_folder_the_database_cannot_be_made_in_is_refused_in_words(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    local_runtime._refuse_a_folder_postgres_cannot_name()  # CI's own folders are plain
    monkeypatch.setattr(local_runtime, "pg_files_dir", lambda: Path("C:/") / name)  # not there

    with pytest.raises(local_runtime.LocalRuntimeError, match="named with English letters"):
        local_runtime._refuse_a_folder_postgres_cannot_name()


def test_the_supervisor_gets_the_new_files_only_after_the_copy_is_made(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_runtime, "download_redis", lambda: "redis-server")
    old_folder.running = True  # left running by an earlier start

    wanted = local_runtime.prepare_for_supervisor()

    # Stopped, copied and switched; the supervisor starts it, and its wait begins only then.
    assert (old_folder.stops, old_folder.starts) == (1, 0)
    assert old_folder.copies() == ["pgdata.before-4a"]
    assert wanted["database"]["binaries"] == str(Path("pinned"))


def test_the_copy_is_still_named_after_the_database_moved(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch, runtime: Path
) -> None:
    local_runtime.start_postgres()
    copy = local_runtime.data_root() / "pgdata.before-4a"
    moved = runtime / "moved"
    local_runtime.shutil.copytree(old_folder.pgdata, moved / "pgdata")

    monkeypatch.setattr(settings, "data_dir", str(moved))

    assert local_runtime.database_copy_folders() == [copy]


def test_going_back_and_forward_uses_the_live_folder(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_runtime.start_postgres()
    monkeypatch.setattr(settings, "db_files", "pgserver")
    (old_folder.pgdata / "base" / "1").write_bytes(b"newer rows")

    local_runtime.start_postgres()
    assert local_runtime.pg_binary("pg_ctl") == "old/pg_ctl"

    monkeypatch.setattr(settings, "db_files", "")
    local_runtime.start_postgres()
    assert local_runtime.pg_binary("pg_ctl") == "pinned/pg_ctl"
    assert old_folder.copies() == ["pgdata.before-4a"]
    assert (old_folder.pgdata / "base" / "1").read_bytes() == b"newer rows"


def test_asking_for_the_old_files_downloads_and_copies_nothing(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "db_files", "pgserver")

    local_runtime.start_postgres()

    assert not old_folder.downloaded and old_folder.copies() == []
    assert local_runtime.pg_binary("pg_ctl") == "old/pg_ctl"


def test_without_room_for_the_copy_the_old_files_stay(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    usage = local_runtime.shutil.disk_usage(local_runtime.data_root())
    monkeypatch.setattr(local_runtime.shutil, "disk_usage", lambda _path: usage._replace(free=1024))

    local_runtime.start_postgres()

    assert "Not enough free space" in capsys.readouterr().out
    assert old_folder.copies() == [] and old_folder.starts == 1
    assert local_runtime.pg_binary("pg_ctl") == "old/pg_ctl"


def test_a_failed_copy_is_not_taken_for_a_good_one(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(source: Path, target: Path) -> int:
        target.mkdir()
        raise data_move.DataMoveError("Copy check failed for 1.")

    good = data_move.copy_verified
    monkeypatch.setattr(data_move, "copy_verified", broken)
    local_runtime.start_postgres()
    assert old_folder.copies() == ["pgdata.before-4a.partial"]
    assert not local_runtime.switched_to_pinned()

    monkeypatch.setattr(data_move, "copy_verified", good)
    local_runtime.start_postgres()
    assert old_folder.copies() == ["pgdata.before-4a"]
    assert local_runtime.switched_to_pinned()


def test_without_the_download_the_old_files_stay(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline() -> None:
        raise local_runtime.LocalRuntimeError("The database files could not be downloaded.")

    monkeypatch.setattr(local_runtime, "download_postgres", offline)

    local_runtime.start_postgres()

    assert old_folder.copies() == [] and old_folder.starts == 1
    old_folder.old_installed = False
    with pytest.raises(local_runtime.LocalRuntimeError, match="could not be downloaded"):
        local_runtime.start_postgres()


def test_until_the_files_are_published_nothing_changes(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(local_runtime, "pinned_files_available", lambda: False)
    old_folder.running = True

    local_runtime.start_postgres()
    old_folder.running = False
    local_runtime.start_postgres()

    assert not old_folder.downloaded and old_folder.copies() == []
    assert (old_folder.stops, old_folder.starts) == (0, 1)
    assert capsys.readouterr().out == ""


def test_a_failed_start_says_how_to_go_back(old_folder: Folder) -> None:
    old_folder.start_fails = True

    for _ in range(2):
        with pytest.raises(local_runtime.LocalRuntimeError, match="DB_FILES=pgserver"):
            local_runtime.start_postgres()

    assert old_folder.copies() == ["pgdata.before-4a"]


def test_a_server_left_running_is_stopped_before_the_copy(old_folder: Folder) -> None:
    old_folder.running = True

    local_runtime.start_postgres()

    assert (old_folder.stops, old_folder.starts) == (1, 1)
    assert old_folder.copies() == ["pgdata.before-4a"]


def test_a_database_the_app_is_using_is_left_alone(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def in_use() -> None:
        raise local_setup.SetupError("still running")

    monkeypatch.setattr(local_setup, "refuse_if_running", in_use)
    old_folder.running = True

    local_runtime.start_postgres()

    assert (old_folder.stops, old_folder.starts) == (0, 0)
    assert old_folder.copies() == [] and not local_runtime.switched_to_pinned()


def test_a_folder_of_another_major_version_is_not_touched(old_folder: Folder) -> None:
    (old_folder.pgdata / "PG_VERSION").write_text("15", encoding="utf-8")

    with pytest.raises(local_runtime.LocalRuntimeError, match="PostgreSQL 15"):
        local_runtime.start_postgres()

    assert not old_folder.downloaded and old_folder.copies() == []
    assert (old_folder.starts, old_folder.stops) == (0, 0)


def test_an_unknown_value_in_env_is_refused(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "db_files", "newest")

    with pytest.raises(local_runtime.LocalRuntimeError, match="DB_FILES"):
        local_runtime.start_postgres()


def test_a_full_disk_at_the_switch_leaves_the_old_files(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(_copy: Path | None) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(local_runtime, "_record_switch", full)

    local_runtime.start_postgres()

    assert "no space left on device" in capsys.readouterr().out
    assert old_folder.starts == 1 and local_runtime.pg_binary("pg_ctl") == "old/pg_ctl"


def missing() -> None:
    raise local_runtime.LocalRuntimeError("The database files could not be downloaded.")


def test_a_switched_database_without_its_files_says_what_opens_it(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    local_runtime.start_postgres()
    old_folder.downloaded = False
    monkeypatch.setattr(local_runtime, "download_postgres", missing)
    capsys.readouterr()

    local_runtime.start_postgres()

    assert "earlier database files open your database" in capsys.readouterr().out
    assert local_runtime.pg_binary("pg_ctl") == "old/pg_ctl"


@pytest.mark.parametrize("record", ["made by the pinned files", "unreadable"])
def test_the_earlier_files_never_open_a_database_the_pinned_ones_made(
    old_folder: Folder, monkeypatch: pytest.MonkeyPatch, record: str
) -> None:
    local_runtime._record_switch(None)
    if record == "unreadable":
        (old_folder.pgdata / local_runtime.SWITCH_RECORD).write_text("{", encoding="utf-8")

    monkeypatch.setattr(settings, "db_files", "pgserver")
    with pytest.raises(local_runtime.LocalRuntimeError, match="Remove the line DB_FILES"):
        local_runtime.start_postgres()

    monkeypatch.setattr(settings, "db_files", "")
    monkeypatch.setattr(local_runtime, "download_postgres", missing)
    with pytest.raises(local_runtime.LocalRuntimeError, match="cannot open it"):
        local_runtime.start_postgres()
    assert local_runtime.pg_binary("pg_ctl") is None

    assert (old_folder.starts, old_folder.stops) == (0, 0)


def test_a_new_database_that_does_not_start_offers_no_way_back(old_folder: Folder) -> None:
    local_runtime._record_switch(None)
    old_folder.start_fails = True

    with pytest.raises(local_runtime.LocalRuntimeError, match="did not start") as failed:
        local_runtime.start_postgres()

    assert "DB_FILES" not in str(failed.value)
