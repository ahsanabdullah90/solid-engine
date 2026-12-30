"""The database folder was moved: find it again, take only the same database, change one line."""

import json
import stat
from pathlib import Path

import pytest

from app.services import data_move, local_runtime, lost_database, lost_database_window
from app.services.lost_database import Identity, Refused
from app.services.root_marker import MARKER_NAME

NOTED = "Tue Dec 29 10:00:00 2026"
ENV = (
    b"\xef\xbb\xbf# my settings\r\nPOSTGRES_PASSWORD=p=w # x\r\nDATA_DIR=C:\\old\r\nREDIS_URL=r\r\n"
)


class FakeUi:
    def __init__(self, answers=(), picks=(), yes=False):
        self.answers, self.picks, self.yes = list(answers), list(picks), yes
        self.asked: list[str] = []
        self.confirmed: list[str] = []

    def ask(self, text):
        self.asked.append(text)
        return self.answers.pop(0) if self.answers else None

    def pick(self):
        return self.picks.pop(0)

    def confirm(self, text):
        self.confirmed.append(text)
        return self.yes


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A note of the last good start, a .env, and folders that hold made-up databases."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    env = tmp_path / ".env"
    env.write_bytes(ENV)
    databases: dict[Path, Identity] = {}
    monkeypatch.setattr(lost_database, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(local_runtime, "data_root", lambda: Path(lost_database.settings.data_dir))
    monkeypatch.setattr(local_runtime, "pgdata_dir", lambda: local_runtime.data_root() / "pgdata")
    monkeypatch.setattr(lost_database, "identity", lambda pgdata: databases.get(pgdata.parent))
    monkeypatch.setattr(lost_database, "detect_cloud_sync_folders", lambda: [])
    monkeypatch.setattr(lost_database.settings, "data_dir", str(tmp_path / "old"))
    monkeypatch.delenv("DATA_DIR", raising=False)

    def make(name: str, system: str = "111", checkpoint: str = NOTED) -> Path:
        folder = tmp_path / name
        (folder / "pgdata" / "global").mkdir(parents=True)
        (folder / "pgdata" / "PG_VERSION").write_text("16")
        (folder / "pgdata" / "global" / "pg_control").write_text("x")
        databases[folder.resolve()] = Identity(system, checkpoint)
        return folder

    def note(watched=(), started="") -> None:
        noted = {"system": "111", "checkpoint": NOTED, "watched": [str(w) for w in watched]}
        noted["noted"] = started
        lost_database.note_path().write_text(json.dumps(noted))

    class App:
        pass

    built = App()
    built.path, built.env, built.make, built.note = tmp_path, env, make, note
    return built


def changed_to(app, folder: Path) -> bytes:
    return ENV.replace(b"DATA_DIR=C:\\old", f"DATA_DIR={folder.resolve()}".encode())


@pytest.mark.parametrize("name", ["moved/SolidEngine-Database", "old-renamed"])
def test_a_moved_or_renamed_folder_is_found_and_only_its_line_changes(app, name):
    app.note()
    folder = app.make(name)
    ui = FakeUi(answers=["show"], picks=[str(folder)])
    lost_database.settle(ui, app.env)
    assert app.env.read_bytes() == changed_to(app, folder)
    assert "old" in ui.asked[0] and not ui.confirmed
    assert lost_database.settings.data_dir == str(folder.resolve())


def test_choosing_pgdata_itself_means_the_folder_around_it(app):
    app.note()
    folder = app.make("moved")
    assert lost_database.take(folder / "pgdata", FakeUi(), app.env)
    assert app.env.read_bytes() == changed_to(app, folder)


def test_try_again_goes_on_once_the_drive_is_back(app):
    app.note()

    class Plugged(FakeUi):
        def ask(self, text):
            app.make("old")
            return "again"

    lost_database.settle(Plugged(), app.env)
    assert app.env.read_bytes() == ENV


def test_a_wrong_folder_and_another_database_are_refused_and_giving_up_stops(app):
    app.note()
    empty = app.path / "empty"
    empty.mkdir()
    other = app.make("other", system="222")
    ui = FakeUi(answers=["show", "show"], picks=[str(empty), str(other)])
    with pytest.raises(local_runtime.LocalRuntimeError, match="was not found"):
        lost_database.settle(ui, app.env)
    assert "no Solid Engine database" in ui.asked[1]
    assert "different database" in ui.asked[2]
    assert app.env.read_bytes() == ENV
    assert list(empty.iterdir()) == []


@pytest.mark.parametrize("yes", [False, True])
def test_an_older_copy_of_the_same_database_is_said_to_be_older(app, yes):
    app.note()
    copy = app.make("copy", checkpoint="Mon Dec 28 09:30:00 2026")
    ui = FakeUi(yes=yes)
    assert lost_database.take(copy, ui, app.env) is yes
    assert "older copy" in ui.confirmed[0]
    assert "28 December 2026 at 09:30" in ui.confirmed[0]
    assert "29 December 2026 at 10:00" in ui.confirmed[0]
    assert app.env.read_bytes() == (changed_to(app, copy) if yes else ENV)


def test_a_copy_saved_before_the_last_start_is_questioned(app):
    """It carries the same checkpoint the app noted at that start."""
    app.note(started="2026-12-30T08:00:00+00:00")
    copy = app.make("copy")
    ui = FakeUi()
    assert not lost_database.take(copy, ui, app.env)
    assert "older copy" in ui.confirmed[0]
    moved = app.make("moved", checkpoint="Thu Dec 31 18:00:00 2026")
    assert lost_database.take(moved, FakeUi(), app.env)  # saved after that start: no question


def test_windows_checkpoint_times_are_read_too():
    assert lost_database._when("12/28/26 09:30:00") < lost_database._when("12/29/26 10:00:00")


@pytest.mark.parametrize("yes", [False, True])
def test_without_a_note_the_date_is_shown_and_a_yes_is_needed(app, yes):
    folder = app.make("moved")
    ui = FakeUi(yes=yes)
    assert lost_database.take(folder, ui, app.env) is yes
    assert "last changed on" in ui.confirmed[0]
    assert app.env.read_bytes() == (changed_to(app, folder) if yes else ENV)


def test_a_read_only_settings_file_is_left_alone_and_said(app):
    app.note()
    folder = app.make("moved")
    app.env.chmod(stat.S_IRUSR)
    ui = FakeUi(answers=["show"], picks=[str(folder)])
    try:
        with pytest.raises(local_runtime.LocalRuntimeError):
            lost_database.settle(ui, app.env)
        assert "read-only" in ui.asked[1]
        assert app.env.read_bytes() == ENV
    finally:
        app.env.chmod(stat.S_IRUSR | stat.S_IWUSR)


@pytest.mark.parametrize("where", ["synced", "watched", "marked", "inside app", "network"])
def test_places_a_database_may_not_live_in(app, monkeypatch, where):
    name = {"synced": "Dropbox/db", "watched": "docs/db", "marked": "docs/db"}.get(where, "db")
    folder = app.make(name)
    app.note(watched=[app.path / "docs"] if where == "watched" else [])
    if where == "marked":
        (app.path / "docs" / MARKER_NAME).write_text("{}")
    if where == "inside app":
        monkeypatch.setattr(lost_database, "REPO_ROOT", app.path)
    if where == "network":
        monkeypatch.setattr(lost_database, "is_network_path", lambda path: True)
    with pytest.raises(Refused):
        lost_database.take(folder, FakeUi(yes=True), app.env)
    assert app.env.read_bytes() == ENV


def test_a_path_with_a_hash_reads_back_whole(app):
    from dotenv import dotenv_values

    odd = app.path / "Ali's # data"
    lost_database.write_data_dir(app.env, odd)
    assert dotenv_values(app.env, encoding="utf-8-sig")["DATA_DIR"] == str(odd)


def test_a_failed_change_leaves_no_copy_of_the_settings_behind(app, monkeypatch):
    def held(*_):
        raise PermissionError("in use")

    monkeypatch.setattr(lost_database.os, "replace", held)
    with pytest.raises(PermissionError):
        lost_database.write_data_dir(app.env, app.path / "db")
    assert app.env.read_bytes() == ENV
    assert not app.env.with_name(".env.tmp").exists()


def test_a_line_is_added_when_there_is_none(app):
    app.env.write_bytes(b"A=1")
    lost_database.write_data_dir(app.env, app.path / "db")
    assert app.env.read_bytes() == f"A=1\nDATA_DIR={app.path / 'db'}\n".encode()


def test_when_it_counts_as_lost(app, monkeypatch):
    assert lost_database.is_lost()  # DATA_DIR names a folder that is not there
    (app.path / "old").mkdir()
    assert not lost_database.is_lost()  # an empty folder for a first start
    app.note()
    assert lost_database.is_lost()  # but not after a database has run: never start empty
    monkeypatch.setattr(lost_database.settings, "data_dir", "")
    assert not lost_database.is_lost()


def test_nothing_to_click_ends_in_words(app, monkeypatch):
    monkeypatch.setenv("SOLID_NO_POPUP", "1")
    with pytest.raises(local_runtime.LocalRuntimeError, match="DATA_DIR"):
        lost_database.settle(lost_database_window.Window(), app.env)


def test_a_folder_of_your_own_is_named(tmp_path):
    assert data_move.own_folder(tmp_path / "Desktop" / "x", tmp_path) == "Desktop"
    assert data_move.own_folder(tmp_path / "data", tmp_path) is None
