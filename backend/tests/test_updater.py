"""The update steps against a pretend PC: a cut or a failure at every point."""

from __future__ import annotations

import ast
import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from app import updater


class Cut(BaseException):
    """The power went: nothing after this point runs, no handler either."""


class World:
    """What survives a cut (the program, the database) and what does not (running parts).

    ``swaps`` says what the installer does with each handed-over swap, in turn ("works" or
    "never"; after the list it works). ``cut_leaves`` is what a power cut leaves of a swap that
    was under way: the "old" program or the "new" one.
    """

    def __init__(self, swaps: tuple[str, ...] = (), cut_leaves: str = "old") -> None:
        self.package = "1"
        self.schema = "1"
        self.other_tables = "1"  # made by the API, outside the migrations
        self.work = ["before the update"]  # what a running app did: never to be lost
        self.copy: tuple[str, str, list[str]] | None = None
        self.running: str | None = "app"
        self.pending: str | None = None  # handed to the installer
        self.swaps = list(swaps)
        self.cut_leaves = cut_leaves
        self.lost: list[str] = []
        self.points = 0
        self.cut_at: int | None = None
        self.fail: str | None = None
        self.called: list[str] = []

    def point(self) -> None:
        if self.points == self.cut_at:
            self.cut_at = None
            self.running = None
            if self.pending and self.cut_leaves == "new":
                self.package = self.pending
            self.pending = None
            raise Cut
        self.points += 1

    def end_process(self) -> None:
        """The process is gone: now the installer swaps the program, or fails to."""
        assert self.pending and self.running is None
        self.point()  # a cut while the folder is being swapped
        how = self.swaps.pop(0) if self.swaps else "works"
        if how == "works":
            self.package = self.pending
        self.pending = None
        self.point()

    def start(self) -> None:
        """The launcher's normal start: the app runs and does things."""
        assert self.pending is None
        assert self.package == self.schema == self.other_tables, "started on the wrong database"
        self.running = "app"
        self.work.append(f"work by {self.package} ({len(self.work)})")

    def _act(self, name: str, effect: Callable[[], None]) -> None:
        self.point()
        self.called.append(name)
        if self.fail == name:
            self.fail = None
            raise RuntimeError(f"{name} failed")
        effect()
        self.point()

    def parts(self) -> updater.Parts:
        def stop() -> None:
            self.running = None

        def database_only() -> None:
            self.running = "database"

        def take_copy() -> None:
            assert self.running == "database"
            self.copy = (self.schema, self.other_tables, list(self.work))

        def hand_over(version: str) -> None:
            assert self.running is None and self.pending is None
            self.pending = version

        def migrate() -> None:
            assert self.running == "database" and self.package == "2"
            self.schema = "2"

        def check_start() -> None:
            assert self.package == self.schema, "this version cannot run on this database"
            self.running = "check"
            self.other_tables = self.package

        def restore_copy(path: str) -> None:
            assert self.running == "database" and path == "copy-1" and self.copy
            assert self.package == "1", "the old version finishes going back"
            schema, other, work = self.copy
            self.lost += [w for w in self.work if w not in work]
            self.schema, self.other_tables, self.work = schema, other, list(work)

        return updater.Parts(
            stop=lambda: self._act("stop", stop),
            database_only=lambda: self._act("database_only", database_only),
            take_copy=lambda: self._act("take_copy", take_copy) or "copy-1",
            apply_package=lambda v: self._act("apply_package", lambda: hand_over(v)),
            migrate=lambda: self._act("migrate", migrate),
            check_start=lambda: self._act("check_start", check_start),
            put_back_package=lambda v: self._act("put_back_package", lambda: hand_over(v)),
            restore_copy=lambda p: self._act("restore_copy", lambda: restore_copy(p)),
        )


@pytest.fixture(autouse=True)
def current(monkeypatch: pytest.MonkeyPatch) -> dict[str, World]:
    """A cut can also fall just before or just after the journal is written.

    Flushing to the disk is left out here (thousands of runs); it has its own test.
    """
    monkeypatch.setattr(updater.os, "fsync", lambda _: None)
    monkeypatch.setattr(updater, "_move_into_place", os.replace)
    holder: dict[str, World] = {}
    save = updater._save

    def watched(path: Path, journal: updater.Journal) -> None:
        holder["world"].point()
        save(path, journal)
        holder["world"].point()

    monkeypatch.setattr(updater, "_save", watched)
    return holder


def _carry_out(world: World, journal: Path, action: str) -> None:
    """Do what the updater said until the app runs: end the process, start again, recover."""
    for _ in range(10):
        if action == updater.START:
            world.start()
            return
        world.end_process()
        action = updater.recover(journal, world.package, world.parts())
    raise AssertionError("the starts never settle")


def _next_start(world: World, journal: Path) -> None:
    _carry_out(world, journal, updater.recover(journal, world.package, world.parts()))


def _update(world: World, journal: Path) -> None:
    _carry_out(world, journal, updater.update(journal, "1", "2", world.parts()))


def _assert_whole(world: World, journal: Path) -> None:
    record = updater.read_journal(journal)
    assert world.package in ("1", "2")
    assert world.schema == world.package == world.other_tables
    assert world.running == "app" and world.pending is None
    assert world.lost == []
    if record is None:
        assert world.package == "1"
    else:
        assert (record.state, world.package) in (("accepted", "2"), ("gone_back", "1"))


def test_an_update_ends_on_the_new_version(tmp_path: Path, current: dict) -> None:
    world = current["world"] = World()
    journal = tmp_path / "journal"

    assert updater.update(journal, "1", "2", world.parts()) == updater.EXIT
    assert world.package == "1" and world.running is None  # nothing runs while it is swapped
    world.end_process()
    assert updater.recover(journal, "2", world.parts()) == updater.START
    world.start()

    _assert_whole(world, journal)
    assert world.package == "2" and "restore_copy" not in world.called


def _survives(world: World, journal: Path, run: Callable[[World, Path], None]) -> bool:
    """False when the run was cut."""
    try:
        run(world, journal)
    except Cut:
        return False
    except updater.UpdaterError as exc:
        assert "Install 1 again" in str(exc)  # cuts used up the tries: the user reinstalls
        world.package = "1"
        _next_start(world, journal)
    return True


@pytest.mark.parametrize("cut_leaves", ["old", "new"])
@pytest.mark.parametrize("failing", [None, "migrate", "check_start"])
def test_a_cut_at_every_point_ends_on_one_version_or_the_other(
    tmp_path: Path, current: dict, cut_leaves: str, failing: str | None
) -> None:
    def fresh() -> World:
        world = current["world"] = World(cut_leaves=cut_leaves)
        world.fail = failing
        return world

    clean = fresh()
    _update(clean, tmp_path / "clean")
    _assert_whole(clean, tmp_path / "clean")
    accepted_seen = 0
    for first in range(clean.points):
        second = 0
        while True:  # and a second cut at every point of the starts after the first
            journal = tmp_path / f"journal-{first}-{second}"
            world = fresh()
            world.cut_at = first
            assert not _survives(world, journal, _update)
            was_accepted = getattr(updater.read_journal(journal), "state", "") == "accepted"
            accepted_seen += was_accepted
            world.points, world.cut_at = 0, second
            recovery_was_cut = not _survives(world, journal, _next_start)
            if recovery_was_cut:
                assert _survives(world, journal, _next_start)
            _assert_whole(world, journal)
            if was_accepted:
                assert world.package == "2" and "restore_copy" not in world.called
            if not recovery_was_cut:
                break
            second += 1
    assert accepted_seen or failing  # some cuts fell after the new version was accepted


@pytest.mark.parametrize(
    "step", ["stop", "database_only", "take_copy", "apply_package", "migrate", "check_start"]
)
def test_a_failing_step_goes_back(tmp_path: Path, current: dict, step: str) -> None:
    world = current["world"] = World()
    world.fail = step

    _update(world, tmp_path / "journal")

    record = updater.read_journal(tmp_path / "journal")
    assert record.state == "gone_back" and world.package == "1"
    assert record.failure.endswith(f"{step} failed")
    _assert_whole(world, tmp_path / "journal")


def test_the_copy_is_put_back_only_if_the_new_version_touched_the_database(
    tmp_path: Path, current: dict
) -> None:
    for step, restored in (("apply_package", False), ("migrate", True), ("check_start", True)):
        world = current["world"] = World()
        world.fail = step
        _update(world, tmp_path / step)
        assert ("restore_copy" in world.called) is restored, step


def test_a_swap_that_never_happens_goes_back_without_touching_the_database(
    tmp_path: Path, current: dict
) -> None:
    world = current["world"] = World(swaps=("never",))

    _update(world, tmp_path / "journal")

    _assert_whole(world, tmp_path / "journal")
    assert world.package == "1"
    assert not {"migrate", "restore_copy", "put_back_package"} & set(world.called)


def test_a_swap_back_that_fails_is_tried_once_more(tmp_path: Path, current: dict) -> None:
    world = current["world"] = World(swaps=("works", "never"))
    world.fail = "migrate"

    _update(world, tmp_path / "journal")

    assert world.called.count("put_back_package") == 2
    _assert_whole(world, tmp_path / "journal")


def test_a_swap_back_that_fails_twice_is_reported(tmp_path: Path, current: dict) -> None:
    journal = tmp_path / "journal"
    world = current["world"] = World(swaps=("works", "never", "never"))
    world.fail = "migrate"

    with pytest.raises(updater.UpdaterError, match="Install 1 again"):
        _update(world, journal)
    with pytest.raises(updater.UpdaterError, match="Install 1 again"):
        _next_start(world, journal)  # it stays reported: no third try

    assert world.called.count("put_back_package") == 2 and world.running != "app"
    world.package = "1"  # reinstalled by hand
    _next_start(world, journal)
    _assert_whole(world, journal)


def test_a_going_back_that_fails_keeps_the_app_stopped_until_it_works(
    tmp_path: Path, current: dict
) -> None:
    journal = tmp_path / "journal"
    world = current["world"] = World()
    world.fail = "migrate"

    def no_restore(_: str) -> None:
        raise RuntimeError("disk full")

    assert updater.update(journal, "1", "2", world.parts()) == updater.EXIT
    world.end_process()
    assert updater.recover(journal, "2", world.parts()) == updater.EXIT  # swap back
    world.end_process()
    broken = updater.Parts(**{**vars(world.parts()), "restore_copy": no_restore})
    with pytest.raises(updater.UpdaterError, match="not finished"):
        updater.recover(journal, "1", broken)

    assert world.running != "app"
    with pytest.raises(updater.UpdaterError, match="recovered first"):
        updater.update(journal, "1", "2", world.parts())
    _next_start(world, journal)
    _assert_whole(world, journal)


@pytest.mark.parametrize("written", [False, True])
def test_nothing_starts_until_acceptance_is_safely_recorded(
    tmp_path: Path, current: dict, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    journal = tmp_path / "journal"
    world = current["world"] = World()
    save = updater._save

    def disk_full(path: Path, record: updater.Journal) -> None:
        accepting = record.state == "accepted"
        if not accepting or written:
            save(path, record)
        if accepting:
            raise OSError("disk full")

    assert updater.update(journal, "1", "2", world.parts()) == updater.EXIT
    world.end_process()
    monkeypatch.setattr(updater, "_save", disk_full)
    if written:  # it can be read, but may not survive a power cut
        with pytest.raises(updater.UpdaterError, match="not safely recorded"):
            updater.recover(journal, "2", world.parts())
        with pytest.raises(updater.UpdaterError, match="cannot be written"):
            updater.recover(journal, "2", world.parts())
        assert world.running != "app" and "restore_copy" not in world.called
        monkeypatch.setattr(updater, "_save", save)
        _next_start(world, journal)
    else:  # it was never written: back to the old version
        _carry_out(world, journal, updater.recover(journal, "2", world.parts()))

    assert world.package == ("2" if written else "1")
    _assert_whole(world, journal)


def test_the_journal_is_on_the_disk_before_saving_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()  # the real flush and move
    flushed: list[str] = []
    fsync = os.fsync

    def spy(handle: int) -> None:
        flushed.append("folder" if stat.S_ISDIR(os.fstat(handle).st_mode) else "file")
        fsync(handle)

    monkeypatch.setattr(updater.os, "fsync", spy)
    journal = tmp_path / "journal"

    updater._save(journal, updater.Journal(old="1", new="2"))
    updater._save(journal, updater.Journal(old="1", new="3"))  # over an earlier one

    assert updater.read_journal(journal).new == "3"
    if sys.platform != "win32":  # Windows moves the file written-through instead
        assert flushed == ["file", "folder"] * 2


@pytest.mark.parametrize("outcome", ["accepted", "gone_back"])
def test_a_disk_that_refuses_writes_does_not_stop_a_settled_update(
    tmp_path: Path, current: dict, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    journal = tmp_path / "journal"
    world = current["world"] = World()
    world.fail = None if outcome == "accepted" else "migrate"
    _update(world, journal)

    def refuse(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(updater, "_save", refuse)

    for _ in range(2):
        _next_start(world, journal)

    assert updater.read_journal(journal).state == outcome
    _assert_whole(world, journal)


def test_an_unsettled_state_is_written_again_before_the_app_starts(
    tmp_path: Path, current: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    current["world"] = World()
    journal = tmp_path / "journal"
    journal.write_text('{"old": "1", "new": "2", "state": "accepted"}', encoding="utf-8")
    save = updater._save
    written: list[bool] = []

    def mark_refused(path: Path, record: updater.Journal) -> None:
        if record.settled:
            raise OSError("disk full")
        written.append(record.settled)
        save(path, record)

    def refuse(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(updater, "_save", refuse)
    with pytest.raises(updater.UpdaterError, match="cannot be written"):
        updater.recover(journal, "2", World().parts())

    monkeypatch.setattr(updater, "_save", mark_refused)  # the flush works, the mark does not
    assert updater.recover(journal, "2", World().parts()) == updater.START
    assert written == [False] and not updater.read_journal(journal).settled


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", '{"state": "updating"}', '{"old": "1", "new": "2", "state": "new-idea"}'],
)
def test_an_unreadable_journal_stops_everything(tmp_path: Path, text: str) -> None:
    journal = tmp_path / "journal"
    journal.write_text(text, encoding="utf-8")
    world = World()

    with pytest.raises(updater.UpdaterError):
        updater.recover(journal, "1", world.parts())

    assert world.called == []


def test_a_field_added_by_another_version_is_ignored(tmp_path: Path, current: dict) -> None:
    current["world"] = World()
    journal = tmp_path / "journal"
    journal.write_text(
        json.dumps({"old": "1", "new": "2", "state": "accepted", "later": 1}), encoding="utf-8"
    )
    assert updater.recover(journal, "2", World().parts()) == updater.START


def test_the_updater_imports_only_the_standard_library() -> None:
    tree = ast.parse(Path(updater.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "." for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert {name.split(".")[0] for name in names} <= set(sys.stdlib_module_names)
