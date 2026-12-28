"""The supervisor's core, with stand-in parts and a stand-in clock: no program is started."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from app.supervisor import core

ORDER = ("database", "redis", "api", "worker", "watcher", "screen")


class Clock:
    def __init__(self) -> None:
        self.time = 1000.0

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds


class Part:
    def __init__(self, name: str, clock: Clock, events: list[str]) -> None:
        self.name, self.log = name, f"{name}.log"
        self.clock, self.events = clock, events
        self.answers = True
        self.code: int | None = None
        self.cannot_start = False
        self.ready_at = 0.0  # no health sign before this time
        self.leaves_after: float | None = 0.0  # seconds after it is asked; None = never
        self.busy_for = 0.0  # seconds after it is asked during which it is finishing
        self.asked_at: float | None = None
        self.starts: list[float] = []
        self.closed_at: float | None = None

    def start(self) -> None:
        if self.cannot_start:
            raise OSError("no such program")
        self.code, self.asked_at = None, None
        self.starts.append(self.clock.time)
        self.events.append(f"start {self.name}")

    def exit_code(self) -> int | None:
        if self.asked_at is not None and self.leaves_after is not None:
            if self.clock.time >= self.asked_at + self.leaves_after:
                self.code = 0
        return self.code

    def healthy(self) -> bool:
        return self.answers and self.code is None and self.clock.time >= self.ready_at

    def finishing(self) -> str | None:
        busy = self.asked_at is not None and self.clock.time < self.asked_at + self.busy_for
        return "moving report.pdf" if busy else None

    def ask_to_stop(self) -> None:
        self.asked_at = self.clock.time
        self.events.append(f"stop {self.name}")

    def kill(self) -> None:
        self.code, self.closed_at = -9, self.clock.time
        self.events.append(f"kill {self.name}")


class App:
    def __init__(self) -> None:
        self.clock = Clock()
        self.events: list[str] = []
        self.said: list[str] = []
        self.parts = {name: Part(name, self.clock, self.events) for name in ORDER}
        self.stop_at = float("inf")
        self.supervisor = core.Supervisor(
            list(self.parts.values()),
            say=self.said.append,
            stop_requested=lambda: self.clock.time >= self.stop_at,
            clock=self.clock,
        )

    def __getitem__(self, name: str) -> Part:
        return self.parts[name]

    def watch(self, seconds: float) -> bool:
        """Look at the parts for so long. False as soon as the app cannot go on."""
        end = self.clock.time + seconds
        while self.clock.time < end:
            if not self.supervisor.tick():
                return False
            self.clock.sleep(core.CHECK_EVERY)
        return True


def started() -> App:
    app = App()
    assert app.supervisor.start()
    app.events.clear()
    return app


# ------------------------------------------------------------------ start
def test_each_part_waits_for_the_one_before_it() -> None:
    app = App()
    app["database"].ready_at = app.clock.time + 30

    assert app.supervisor.start()

    assert app.events == [f"start {name}" for name in ORDER]
    assert app["redis"].starts[0] >= 1030


def test_the_start_does_not_wait_for_the_worker_or_the_watcher() -> None:
    app = App()
    app["worker"].answers = app["watcher"].answers = False
    began = app.clock.time

    assert app.supervisor.start()

    assert app["screen"].starts == [began]


def test_an_essential_part_that_does_not_come_up_stops_what_was_started() -> None:
    app = App()
    app["api"].answers = False

    assert app.supervisor.run() == 1

    assert app.events == [
        "start database",
        "start redis",
        "start api",
        "stop api",
        "stop redis",
        "stop database",
    ]
    assert app.said == ["The api did not answer within 180 seconds. See api.log."]


def test_a_worker_that_cannot_be_started_leaves_the_app_up() -> None:
    app = App()
    app["worker"].cannot_start = True

    assert app.supervisor.start()
    assert app.watch(60)

    assert app["screen"].starts and not app["worker"].starts
    assert "is not started again" in app.said[-1]


def test_a_stop_asked_for_during_the_start_ends_cleanly() -> None:
    app = App()
    app["database"].answers = False
    app.stop_at = app.clock.time + 10

    assert app.supervisor.run() == 0

    assert app.events == ["start database", "stop database"]


# ------------------------------------------------------------------ restarts
def test_a_part_that_ends_is_started_again_at_once_then_more_slowly() -> None:
    app = started()
    api = app["api"]
    delays = []
    for _ in range(4):
        api.code = 1
        ended = app.clock.time
        while len(api.starts) == len(delays) + 1:
            assert app.supervisor.tick()
            app.clock.sleep(0.5)
        delays.append(api.starts[-1] - ended)

    assert [round(delay) for delay in delays] == [0, 1, 2, 4]


def fail_five_times(app: App, name: str) -> bool:
    for _ in range(5):
        app[name].code = 1
        if not app.watch(20):
            return False
    return True


def test_after_five_failures_an_essential_part_stops_the_app() -> None:
    app = started()

    assert not fail_five_times(app, "database")

    assert len(app["database"].starts) == 5
    assert "failed 5 times in 10 minutes" in app.said[-1] and "database.log" in app.said[-1]


def test_after_five_failures_the_worker_is_left_off_and_the_app_stays_up() -> None:
    app = started()

    assert fail_five_times(app, "worker")
    assert app.watch(600)

    assert len(app["worker"].starts) == 5
    assert len(app["api"].starts) == 1


def test_failures_more_than_ten_minutes_apart_are_not_added_up() -> None:
    app = started()

    for _ in range(8):
        app["api"].code = 1
        assert app.watch(700)

    assert len(app["api"].starts) == 9


def test_a_silent_worker_is_only_hung_after_ten_minutes() -> None:
    app = started()
    assert app.watch(30)
    app["worker"].answers = False
    silent_from = app.clock.time

    assert app.watch(590)
    assert app["worker"].closed_at is None
    assert app.watch(30)

    assert app["worker"].closed_at is not None
    assert app["worker"].closed_at - silent_from >= 590
    assert len(app["worker"].starts) == 2


def test_parts_behind_a_silent_database_are_not_called_hung() -> None:
    app = started()
    app["database"].answers = app["api"].answers = False

    assert app.watch(150)

    assert "kill database" in app.events
    assert "kill api" not in app.events


# ------------------------------------------------------------------ stop
def test_the_screen_goes_first_and_the_database_last() -> None:
    app = started()

    app.supervisor.stop()

    assert app.events == [f"stop {name}" for name in core.STOP_ORDER]


def test_a_part_that_does_not_leave_is_closed_after_twenty_seconds() -> None:
    app = started()
    app["api"].leaves_after = None
    began = app.clock.time

    app.supervisor.stop()

    assert 20 <= app["api"].closed_at - began < 21
    assert app.events[-1] == "stop database"


def test_a_stop_waits_for_work_on_a_file_and_says_what_it_is() -> None:
    app = started()
    worker = app["worker"]
    worker.busy_for, worker.leaves_after = 60, 65
    began = app.clock.time

    app.supervisor.stop()

    assert worker.closed_at is None and worker.code == 0
    assert app.clock.time - began >= 65
    assert app.said == ["The worker is finishing: moving report.pdf"]


def test_a_stop_never_waits_more_than_two_minutes() -> None:
    app = started()
    worker = app["worker"]
    worker.busy_for, worker.leaves_after = 10_000, None
    began = app.clock.time

    app.supervisor.stop()

    assert 120 <= worker.closed_at - began < 121


def test_one_part_that_cannot_be_stopped_does_not_keep_the_others_running() -> None:
    app = started()

    def refuse() -> None:
        raise OSError("access denied")

    app["api"].ask_to_stop = refuse

    app.supervisor.stop()

    assert app.events[-1] == "stop database"
    assert "could not be stopped" in app.said[0]


def test_every_part_has_rules_and_a_place_in_the_stop_order() -> None:
    assert set(core.RULES) == set(core.STOP_ORDER) == set(ORDER)


def test_the_supervisor_needs_only_the_standard_library() -> None:
    package = Path(core.__file__).parent
    for source in package.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] if not node.level else []
            else:
                continue
            for name in names:
                own = name == "app.supervisor" or name.startswith("app.supervisor.")
                assert own or name.split(".")[0] in sys.stdlib_module_names, (source.name, name)
