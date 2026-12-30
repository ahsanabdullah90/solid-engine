"""The app's data folders are kept to this account, SYSTEM and Administrators."""

import subprocess
import sys

import pytest

from app.services import database_copy, folder_rights
from app.services.folder_rights import others_in

ME = "S-1-5-21-1-2-3-1001"
NAMES = {"SY": "S-1-5-18", "BA": "S-1-5-32-544", "BU": "S-1-5-32-545", "AU": "S-1-5-11"}


def full(sid):
    return NAMES.get(sid, sid)


def test_only_other_accounts_are_reported():
    private = f"D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{ME})(A;OICIIO;GA;;;S-1-3-0)"
    assert others_in(private, ME, full) == []
    under_a_drive = private + "(A;OICIID;0x1200a9;;;BU)(A;ID;LC;;;AU)(D;;FA;;;S-1-1-0)"
    assert others_in(under_a_drive, ME, full) == [
        NAMES["BU"],
        NAMES["AU"],
    ]
    assert others_in("D:NO_ACCESS_CONTROL", ME) == ["S-1-1-0"]


def test_a_folder_with_other_things_in_it_is_never_the_apps(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "pgdata").mkdir(parents=True)
    (data / "db_snapshots").mkdir()
    (data / "db_snapshots" / "solid_engine_x.dump").write_text("x")
    monkeypatch.setattr(folder_rights.paths, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(folder_rights.paths, "BUNDLED_DIR", None)
    monkeypatch.setattr(folder_rights.local_runtime, "data_root", lambda: data)
    assert folder_rights.own_folders() == [data, data / "pgdata", data / "db_snapshots"]
    (data / "holiday photos").mkdir()
    (data / "db_snapshots" / "notes.txt").write_text("x")
    assert folder_rights.own_folders() == [data / "pgdata"]


def test_nothing_is_done_where_files_are_already_their_owners(tmp_path):
    if sys.platform == "win32":
        pytest.skip("Windows rights are tested below")
    assert not folder_rights.open_to_others(tmp_path)
    assert folder_rights.keep_private(tmp_path)


def test_what_cannot_be_read_is_never_counted_as_private(tmp_path, monkeypatch):
    def unreadable(folder):
        raise OSError("no access")

    monkeypatch.setattr(folder_rights.sys, "platform", "win32")
    monkeypatch.setattr(folder_rights, "_sddl", unreadable)
    monkeypatch.setattr(folder_rights, "_me", lambda: ME)
    monkeypatch.setattr(folder_rights, "_system32", lambda name: name)
    monkeypatch.setattr(folder_rights, "_run", lambda *command: None)
    monkeypatch.setattr(folder_rights, "own_folders", lambda: [tmp_path])
    assert not folder_rights.open_to_others(tmp_path)  # quiet on the card
    assert not folder_rights.keep_private(tmp_path)
    assert folder_rights.make_private() == [tmp_path]


def test_a_copy_on_a_backup_place_never_has_its_rights_changed(tmp_path, monkeypatch):
    changed: list[object] = []
    monkeypatch.setattr(folder_rights, "keep_private", changed.append)
    monkeypatch.setattr(folder_rights, "_run", lambda *command: changed.append(command))
    monkeypatch.setattr(database_copy, "pg_dump_command", lambda *a: (["pg_dump"], None))
    monkeypatch.setattr(database_copy, "dump_and_verify", lambda *a: {"status": "failed"})
    database_copy.backup_postgres_db(tmp_path / "backup place")
    assert (tmp_path / "backup place" / "db_snapshots").is_dir()
    assert changed == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access lists")
def test_on_windows_an_open_folder_is_closed_and_stays_usable(tmp_path):
    folder = tmp_path / "data"
    (folder / "pgdata").mkdir(parents=True)
    (folder / "pgdata" / "PG_VERSION").write_text("16")
    icacls = folder_rights._system32("icacls.exe")
    subprocess.run([icacls, str(folder), "/grant", "*S-1-5-32-545:(OI)(CI)F"], check=True)
    assert folder_rights.open_to_others(folder)
    assert folder_rights.open_to_others(folder / "pgdata")

    assert folder_rights.keep_private(folder)
    assert not folder_rights.open_to_others(folder)
    assert not folder_rights.open_to_others(folder / "pgdata")
    (folder / "pgdata" / "new").write_text("still mine")
    assert (folder / "pgdata" / "PG_VERSION").read_text() == "16"
