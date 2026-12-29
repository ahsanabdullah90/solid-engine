"""A copy of the app that is being moved, or has moved, starts nothing."""

from __future__ import annotations

import asyncio
import sys
from fnmatch import fnmatch
from pathlib import Path

import pytest

from app import move_state, paths
from app.move_state import Journal, Marker
from app.services.folder_guard import unsafe_folder_reason

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR / "scripts"))


@pytest.fixture
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A made-up clone and a made-up new data folder, standing in for the app's own."""
    clone, home = tmp_path / "clone", tmp_path / "home"
    clone.mkdir()
    home.mkdir()
    monkeypatch.setattr(paths, "PROGRAM_DIR", clone)
    monkeypatch.setattr(paths, "DATA_HOME", home)
    return clone, home


def test_a_clone_with_no_marker_runs_as_usual(places: tuple[Path, Path]) -> None:
    assert move_state.clone_refusal() is None
    assert move_state.unfinished_move() is None


def test_the_marker_says_why_nothing_starts(places: tuple[Path, Path]) -> None:
    clone, home = places
    move_state.write_marker(clone, Marker(move_state.MOVING, str(home)))
    reason = move_state.clone_refusal()
    assert reason and "being moved" in reason and "cancel-move" in reason and str(home) in reason

    move_state.write_marker(clone, Marker(move_state.MOVING, str(home), can_cancel=False))
    assert "cancel-move" not in move_state.clone_refusal()

    move_state.write_marker(clone, Marker(move_state.MOVED, str(home), can_cancel=False))
    assert "has moved to" in move_state.clone_refusal()
    assert not list(clone.glob("*.tmp"))


@pytest.mark.parametrize(
    "content", ["", "{", "[]", '{"state": "moving"}', '{"state": "gone", "destination": "x"}']
)
def test_a_marker_that_cannot_be_read_stops_the_start(
    places: tuple[Path, Path], content: str
) -> None:
    clone, _ = places
    (clone / move_state.MARKER_NAME).write_text(content, encoding="utf-8")

    assert "cannot be read" in move_state.clone_refusal()
    with pytest.raises(move_state.Unreadable):
        move_state.cancel_from_clone()
    assert (clone / move_state.MARKER_NAME).read_text(encoding="utf-8") == content


@pytest.mark.parametrize("state", move_state.JOURNAL_STATES)
def test_only_a_finished_move_lets_the_worker_and_watcher_run(
    places: tuple[Path, Path], state: str
) -> None:
    clone, home = places
    move_state.write_journal(home, Journal(state, str(clone)))

    assert move_state.read_journal(home) == Journal(state, str(clone))
    assert (move_state.unfinished_move() is None) == (state == move_state.DONE)


def test_a_damaged_journal_stops_the_worker_and_watcher(places: tuple[Path, Path]) -> None:
    (places[1] / move_state.JOURNAL_NAME).write_text('{"state": "done"}', encoding="utf-8")

    assert "cannot be read" in move_state.unfinished_move()


def test_cancelling_from_the_clone_lets_it_run_again(places: tuple[Path, Path]) -> None:
    clone, home = places
    assert "No move" in move_state.cancel_from_clone()
    move_state.write_marker(clone, Marker(move_state.MOVING, str(home)))

    assert "cancelled" in move_state.cancel_from_clone()
    assert move_state.clone_refusal() is None


@pytest.mark.parametrize("marker", [(move_state.MOVING, False), (move_state.MOVED, True)])
def test_a_move_past_the_way_back_is_not_cancelled(
    places: tuple[Path, Path], marker: tuple[str, bool]
) -> None:
    clone, home = places
    move_state.write_marker(clone, Marker(marker[0], str(home), marker[1]))

    with pytest.raises(move_state.CannotCancel):
        move_state.cancel_from_clone()
    assert move_state.read_marker(clone) is not None


def test_no_cancel_while_the_move_is_being_worked_on(places: tuple[Path, Path]) -> None:
    clone, home = places
    move_state.write_marker(clone, Marker(move_state.MOVING, str(home)))

    with move_state.held_lock(clone):
        with pytest.raises(move_state.MoveBusy):
            move_state.cancel_from_clone()
        assert move_state.clone_refusal() is not None
    assert "cancelled" in move_state.cancel_from_clone()


@pytest.mark.parametrize("command", [["start"], ["restore-check", "x.dump"], ["move-data", "x"]])
def test_the_launchers_start_nothing_in_a_marked_clone(
    places: tuple[Path, Path], command: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    import local_services
    import migrate

    clone, home = places
    move_state.write_marker(clone, Marker(move_state.MOVING, str(home)))

    assert local_services.main(command) == 1
    assert migrate.main([]) == 1
    assert migrate.main(["--without-copy"]) == 1
    assert capsys.readouterr().out.count("being moved") == 3


def test_the_cancel_command_takes_the_marker_away(places: tuple[Path, Path]) -> None:
    import local_services

    clone, home = places
    move_state.write_marker(clone, Marker(move_state.MOVING, str(home)))

    assert local_services.main(["cancel-move"]) == 0
    assert move_state.read_marker(clone) is None


def test_parts_started_by_hand_refuse_too(places: tuple[Path, Path]) -> None:
    from app.watcher.daemon import run_watcher_daemon
    from app.workers.arq_worker import on_worker_startup

    clone, home = places
    move_state.write_marker(clone, Marker(move_state.MOVING, str(home)))

    for start in (run_watcher_daemon(), on_worker_startup({})):
        with pytest.raises(RuntimeError, match="being moved"):
            asyncio.run(start)


def test_the_folder_left_behind_stays_one_of_the_apps_own_places(
    places: tuple[Path, Path], tmp_path: Path
) -> None:
    clone, home = places
    inside = clone / "photos"
    inside.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert unsafe_folder_reason(inside, []) is None

    move_state.write_journal(home, Journal(move_state.DONE, str(clone)))
    for folder in (clone, inside, tmp_path):  # is it, sits in it, holds it
        assert "moved" in unsafe_folder_reason(folder, [])
    assert unsafe_folder_reason(elsewhere, []) is None

    # A marker says so by itself, whatever this copy remembers.
    move_state.write_marker(elsewhere, Marker(move_state.MOVED, str(home), can_cancel=False))
    (elsewhere / "sub").mkdir()
    assert "moved" in unsafe_folder_reason(elsewhere / "sub", [])


def test_git_leaves_the_moves_files_alone() -> None:
    # "git stash -u" and "git clean" would otherwise take the marker, which reads as cancelled.
    ignored = (BACKEND_DIR.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".solid_moving.*" in ignored
    for name in (move_state.MARKER_NAME, move_state.LOCK_NAME, f"{move_state.MARKER_NAME}.tmp"):
        assert fnmatch(name, ".solid_moving.*")
