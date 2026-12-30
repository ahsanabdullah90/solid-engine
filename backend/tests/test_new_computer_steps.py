"""Loading across a restart: a cut at any point is told apart, and only a loaded database that
never started is swapped back."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from test_new_pc import _copy_of, _fill_the_other_computer, _run, pcs
from test_rename_recovery import pytestmark as pytestmark

from app import load_state, paths
from app.services import new_pc_steps, update_restore
from app.services.local_runtime import db_params
from app.supervisor import run as supervisor

__all__ = ["pcs"]


@pytest.fixture(autouse=True)
def _data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "DATA_HOME", tmp_path / "home")
    assert load_state.file("result").parent == tmp_path / "home"


def _in_place(old: str, tmp_path: Path) -> tuple[Path, Path]:
    place = tmp_path / "place"
    folder = place / "old-pc-0a1b2c" / "db_snapshots"
    folder.mkdir(parents=True)
    return _copy_of(old, folder), place


def _folders(database: str) -> int:
    return _run(database, "SELECT count(*) FROM watched_roots")[0][0]


def test_a_request_is_done_once_and_confirmed_when_the_app_is_up(
    pcs: tuple[str, str], tmp_path: Path
) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    dump, place = _in_place(old, tmp_path)
    new_pc_steps.ask(dump, place)

    assert load_state.waiting() and new_pc_steps.run() == "The backup was loaded."

    assert _folders(new) == 1 and load_state.unconfirmed() and not load_state.waiting()
    assert new_pc_steps.run() is None
    new_pc_steps.dismiss()  # the way back stays until the app has been up
    assert load_state.unconfirmed()
    load_state.confirm()
    assert not load_state.unconfirmed()
    with pytest.raises(update_restore.UpdateRestoreError):
        new_pc_steps.go_back()


def test_a_copy_from_somewhere_else_is_not_loaded(pcs: tuple[str, str], tmp_path: Path) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    dump, _ = _in_place(old, tmp_path)
    new_pc_steps.ask(dump, tmp_path / "another place")

    said = new_pc_steps.run()

    assert "not a copy from the backup place" in said and _folders(new) == 0
    assert new_pc_steps.result()["state"] == "failed" and not load_state.unconfirmed()


@pytest.mark.parametrize("after_the_swap", [False, True])
def test_a_cut_is_judged_by_what_the_database_says(
    pcs: tuple[str, str], tmp_path: Path, after_the_swap: bool
) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    dump, place = _in_place(old, tmp_path)
    new_pc_steps.ask(dump, place)
    request = tmp_path / "home" / "load-request.json"
    running = tmp_path / "home" / "load-running.json"
    if after_the_swap:  # the load got through, and the power went before the result was written
        shutil.copy(request, tmp_path / "kept")
        new_pc_steps.run()
        shutil.copy(tmp_path / "kept", running)
        (tmp_path / "home" / "load-result.json").unlink()
    else:
        request.replace(running)

    said = new_pc_steps.run()

    assert not running.exists()
    if after_the_swap:
        assert said == "The backup was loaded." and load_state.unconfirmed()
        assert new_pc_steps.result()["kept_database"].startswith(new[:30])
    else:
        assert said == new_pc_steps.CUT_OFF and _folders(new) == 0


def test_a_loaded_database_that_never_started_is_swapped_back(
    pcs: tuple[str, str], tmp_path: Path
) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    dump, place = _in_place(old, tmp_path)
    new_pc_steps.ask(dump, place)
    new_pc_steps.run()

    assert new_pc_steps.go_back() == new_pc_steps.NOT_STARTED

    assert _folders(new) == 0 and new_pc_steps.result()["state"] == "went_back"
    live = str(db_params()["database"])[:30]
    kept = _run("postgres", f"SELECT datname FROM pg_database WHERE datname LIKE '{live}_loaded_%'")
    assert len(kept) == 1 and _folders(kept[0][0]) == 1  # nothing is dropped


@pytest.mark.parametrize("after_the_swap", [False, True])
def test_a_cut_while_going_back_is_finished_at_the_next_start(
    pcs: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_the_swap: bool
) -> None:
    old, new = pcs
    _fill_the_other_computer(old)
    dump, place = _in_place(old, tmp_path)
    new_pc_steps.ask(dump, place)
    new_pc_steps.run()
    real = update_restore._swap

    def cut(live: str, restored: str, kept: str) -> None:
        if after_the_swap:
            real(live, restored, kept)
        raise KeyboardInterrupt  # the power goes

    monkeypatch.setattr(update_restore, "_swap", cut)
    with pytest.raises(KeyboardInterrupt):
        new_pc_steps.go_back()
    monkeypatch.setattr(update_restore, "_swap", real)
    assert load_state.waiting() and not load_state.unconfirmed()
    new_pc_steps.dismiss()  # not while it is under way

    assert new_pc_steps.run() == new_pc_steps.NOT_STARTED

    assert _folders(new) == 0 and new_pc_steps.result()["state"] == "went_back"
    assert not load_state.waiting()


def test_a_running_file_that_cannot_be_read_does_not_stay(tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "load-running.json").write_text("not json", "utf-8")

    assert new_pc_steps.run() == new_pc_steps.UNKNOWN

    assert not load_state.waiting() and new_pc_steps.result()["state"] == "failed"


@pytest.mark.parametrize(
    ("failures", "unconfirmed", "ran"),
    [
        (0, True, ["migrate.py"]),
        (1, True, ["migrate.py", "migrate.py"]),
        (2, True, ["migrate.py", "migrate.py", "load_copy.py --back", "migrate.py"]),
        (1, False, ["migrate.py"]),
    ],
)
def test_the_start_swaps_back_only_after_two_failed_updates_of_a_new_load(
    monkeypatch: pytest.MonkeyPatch, failures: int, unconfirmed: bool, ran: list[str]
) -> None:
    done: list[str] = []
    left = [failures]

    def step(say: object, script: str, *args: str) -> None:
        done.append(" ".join([script, *args]))
        if script == "migrate.py" and left[0]:
            left[0] -= 1
            raise supervisor.CannotStart("no")

    monkeypatch.setattr(supervisor, "step", step)
    monkeypatch.setattr(load_state, "unconfirmed", lambda: unconfirmed)

    if failures and not unconfirmed:
        with pytest.raises(supervisor.CannotStart):
            supervisor._update_database(None)
    else:
        supervisor._update_database(None)

    assert done == ran
