"""The supervisor's core, with stand-in parts and a stand-in clock: no program is started."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from app.supervisor import core, ending

ORDER = ("database", "redis", "api", "worker", "watcher")
ALONE = "move"  # the move part runs by itself, before the app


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
        self.will_not_close = False  # kill() fails and no second one is started beside it
        self.cannot_tell: Exception | None = None  # raised when asked whether it still runs
        self.refused: str | None = None  # it ends at once, saying why it will not run

    def start(self) -> None:
        if self.will_not_close and self.code is None and self.starts:
            raise OSError("the earlier one is still running")
        if self.cannot_start:
            raise OSError("no such program")
        self.code, self.asked_at = None, None
        self.starts.append(self.clock.time)
        self.events.append(f"start {self.name}")
        if self.refused:
            self.code = 4

    def exit_code(self) -> int | None:
        if self.cannot_tell:
            raise self.cannot_tell
        if self.asked_at is not None and self.leaves_after is not None:
            if self.clock.time >= self.asked_at + self.leaves_after:
                self.code = 0
        return self.code

    def refusal(self) -> str | None:
        return self.refused

    def healthy(self) -> bool:
        return self.answers and self.code is None and self.clock.time >= self.ready_at

    def finishing(self) -> str | None:
        busy = self.asked_at is not None and self.clock.time < self.asked_at + self.busy_for
        return "moving report.pdf" if busy else None

    def ask_to_stop(self) -> None:
        self.asked_at = self.clock.time
        self.events.append(f"stop {self.name}")

    def kill(self) -> None:
        if self.will_not_close:
            raise OSError("it is still running")
        self.code, self.closed_at = -9, self.clock.time
        self.events.append(f"kill {self.name}")


class App:
    def __init__(self) -> None:
        self.clock = Clock()
        self.events: list[str] = []
        self.said: list[str] = []
        self.parts = {name: Part(name, self.clock, self.events) for name in ORDER}
        self.stop_at = self.hurry_at = float("inf")
        self.free: int | None = None  # bytes free on the drive; None = not asked about
        self.full: list[str | None] = []  # what the screen was told
        self.supervisor = core.Supervisor(
            list(self.parts.values()),
            say=self.said.append,
            stop_requested=lambda: self.clock.time >= self.stop_at,
            clock=self.clock,
            hurried=lambda: self.clock.time >= self.hurry_at,
            free_space=lambda: None if self.free is None else (self.free, "D:"),
            full_drive=self.full.append,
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

    assert app["watcher"].starts == [began]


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
    assert app.said == ["The api did not answer within 240 seconds. See api.log."]


def test_a_worker_that_cannot_be_started_leaves_the_app_up() -> None:
    app = App()
    app["worker"].cannot_start = True

    assert app.supervisor.start()
    assert app.watch(60)

    assert app["watcher"].starts and not app["worker"].starts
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
def test_the_database_goes_last() -> None:
    app = started()

    app.supervisor.stop()

    assert app.events == [f"stop {name}" for name in core.STOP_ORDER if name != ALONE]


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


@pytest.mark.parametrize(
    "error", [OSError("access denied"), subprocess.TimeoutExpired("redis-cli", 5)]
)
def test_a_part_that_cannot_be_asked_to_stop_is_closed_and_the_rest_still_stop(
    error: Exception,
) -> None:
    app = started()

    def refuse() -> None:
        raise error

    app["api"].ask_to_stop = refuse

    app.supervisor.stop()

    assert app.events.index("kill api") < app.events.index("stop redis")
    assert app.events[-1] == "stop database"
    assert "could not be stopped" in app.said[0]


def test_a_part_that_can_neither_be_asked_nor_closed_does_not_end_the_stop() -> None:
    app = started()

    def refuse() -> None:
        raise subprocess.TimeoutExpired("taskkill", 5)

    app["worker"].ask_to_stop = app["worker"].kill = refuse

    app.supervisor.stop()

    assert app.events[-1] == "stop database"
    assert "could not be closed" in app.said[-1]


def test_the_database_gets_a_minute_to_stop() -> None:
    app = started()
    app["database"].leaves_after = None
    began = app.clock.time

    app.supervisor.stop()

    assert 60 <= app["database"].closed_at - began < 61


# ------------------------------------------------------------------ slow or failing parts
@pytest.mark.parametrize(("name", "seconds"), [("database", 200), ("api", 150)])
def test_a_restarted_part_gets_as_long_to_come_up_as_at_the_start(name: str, seconds: int) -> None:
    app = started()
    assert app.watch(30)
    part = app[name]
    part.code, part.ready_at = 1, app.clock.time + seconds

    assert app.watch(seconds + 30)

    assert part.closed_at is None and len(part.starts) == 2


def test_a_part_that_answered_is_hung_after_its_usual_time_again() -> None:
    app = started()
    assert app.watch(30)
    app["database"].answers = False

    assert app.watch(75)

    assert app["database"].closed_at is not None


def test_a_hung_part_that_cannot_be_closed_counts_as_a_failure() -> None:
    app = started()
    assert app.watch(30)
    worker = app["worker"]
    worker.answers = False

    def refuse() -> None:
        raise OSError("access denied")

    worker.kill = refuse

    assert app.watch(700)

    assert "The worker could not be closed: access denied" in app.said
    assert any(line.startswith("The worker stopped answering. Starting it") for line in app.said)
    assert len(app["api"].starts) == 1


def test_a_health_check_or_a_start_that_raises_does_not_end_the_app() -> None:
    app = started()

    def refuse() -> bool:
        raise subprocess.TimeoutExpired("pg_isready", 5)

    app["worker"].healthy = refuse
    app["watcher"].start = refuse
    app["watcher"].code = 1

    assert app.watch(60)


# ------------------------------------------------------------------ what a PC does to it
def test_a_part_that_would_not_close_is_still_asked_and_waited_for_at_the_stop() -> None:
    app = started()
    worker = app["worker"]
    worker.answers, worker.will_not_close = False, True
    worker.leaves_after, worker.busy_for = 30.0, 30.0
    assert app.watch(core.RULES["worker"].hung_after + 30)
    assert worker.starts == [worker.starts[0]] and any(
        "could not be started" in x for x in app.said
    )

    began = app.clock.time
    app.supervisor.stop()

    assert "stop worker" in app.events and worker.code == 0
    assert app.clock.time >= began + 30  # waited while it finished


def test_a_part_that_never_started_is_not_waited_for_at_the_stop() -> None:
    app = App()
    app["watcher"].cannot_start = True
    assert app.supervisor.start()

    app.supervisor.stop()

    assert "stop watcher" not in app.events


@pytest.mark.parametrize("name", ["database", "worker"])
def test_not_knowing_whether_a_part_runs_counts_as_running(name: str) -> None:
    app = started()
    app[name].cannot_tell = subprocess.TimeoutExpired("pg_ctl status", 30)

    assert app.watch(120)
    assert f"start {name}" not in app.events and f"kill {name}" not in app.events

    app.supervisor.stop()
    assert f"stop {name}" in app.events and "stop database" in app.events


def test_a_part_is_not_closed_for_the_time_the_pc_slept() -> None:
    app = started()
    app["database"].answers = False  # not yet, right after waking
    app.clock.time += 3 * 3600

    assert app.watch(core.RULES["database"].hung_after - 15)
    assert "kill database" not in app.events

    assert app.watch(30)  # it still does not answer, and this time was watched
    assert "kill database" in app.events


def test_a_stop_is_not_cut_short_by_the_pc_sleeping() -> None:
    app = started()
    worker = app["worker"]
    worker.leaves_after = 10.0
    real = app.clock.sleep

    def sleeps_once(seconds: float) -> None:
        app.clock.sleep = real
        worker.leaves_after = 3600 + 10.0  # it could not move while the PC slept
        app.clock.time += 3600

    app.clock.sleep = sleeps_once
    app.supervisor.stop()

    assert "kill worker" not in app.events and worker.code == 0


# ------------------------------------------------------------------ refusals and steps
def test_an_essential_part_that_refuses_stops_the_app_and_is_not_tried_again() -> None:
    app = App()
    app["api"].refused = "This copy of Solid Engine has moved."
    told: list[str] = []
    app.supervisor = core.Supervisor(
        list(app.parts.values()), say=app.said.append, alert=told.append, clock=app.clock
    )

    assert app.supervisor.run() == 1

    assert len(app["api"].starts) == 1 and not app["worker"].starts
    assert told == ["This copy of Solid Engine has moved."]


@pytest.mark.parametrize("name", ["worker", "watcher"])
def test_a_worker_or_watcher_that_refuses_is_left_off_and_the_app_stays_up(name: str) -> None:
    app = App()
    app[name].refused = "The move is not finished."

    assert app.supervisor.start()
    assert app.watch(600)

    assert len(app[name].starts) == 1
    assert app.said == ["The move is not finished."]


def test_a_refusal_after_a_restart_is_not_tried_again() -> None:
    app = started()
    app["api"].code, app["api"].refused = 1, None
    assert app.watch(5)
    app["api"].refused, app["api"].code = "The installation is damaged.", 4

    assert not app.watch(60)
    assert len(app["api"].starts) == 2


def test_the_work_before_a_part_is_done_after_the_parts_in_front_of_it() -> None:
    app = App()

    def step() -> None:
        app.events.append("update the database")

    app.supervisor = core.Supervisor(
        list(app.parts.values()), say=app.said.append, clock=app.clock, before={"api": step}
    )

    assert app.supervisor.start()

    assert app.events[:4] == ["start database", "start redis", "update the database", "start api"]


@pytest.mark.parametrize("cut_short", [False, True])
def test_a_failed_step_before_a_part_ends_the_start(cut_short: bool) -> None:
    app = App()
    told: list[str] = []
    stop: list[bool] = []

    def step() -> str:
        stop.extend([True] if cut_short else [])
        return "No copy of the database could be made."

    app.supervisor = core.Supervisor(
        list(app.parts.values()),
        say=app.said.append,
        alert=told.append,
        stop_requested=lambda: bool(stop),
        clock=app.clock,
        before={"api": step},
    )

    assert app.supervisor.run() == (0 if cut_short else 1)

    assert app.events == ["start database", "start redis", "stop redis", "stop database"]
    assert told == ([] if cut_short else ["No copy of the database could be made."])


def test_a_stop_is_seen_at_once_and_not_at_the_next_look() -> None:
    app = App()
    ups: list[float] = []
    looks: list[float] = []
    app.supervisor = core.Supervisor(
        list(app.parts.values()),
        say=app.said.append,
        stop_requested=lambda: app.clock.time >= app.stop_at,
        clock=app.clock,
        up=lambda: ups.append(app.clock.time),
        looked=lambda: looks.append(app.clock.time),
    )
    app.stop_at = app.clock.time + 7  # between two looks, five seconds apart

    assert app.supervisor.run() == 0

    assert len(ups) == 1 and len(looks) == 3  # at the start and after each of two looks
    assert app["api"].asked_at is not None and app["api"].asked_at <= app.stop_at + 0.5


def test_every_part_has_rules_and_a_place_in_the_stop_order() -> None:
    assert set(core.RULES) == set(core.STOP_ORDER) == {*ORDER, ALONE}


def test_the_supervisor_needs_only_the_standard_library() -> None:
    package = Path(core.__file__).parent
    # The updater runs before any part, maybe while the libraries are being replaced.
    updating = [package.parent / f"{name}.py" for name in ("updater", "update_run", "load_state")]
    for source in [*package.glob("*.py"), *updating]:
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] if not node.level else []
                if node.module == "app":
                    names = [f"app.{alias.name}" for alias in node.names]
            else:
                continue
            for name in names:
                # app.paths only says where files are, and imports nothing from the app; the two
                # updater modules are held to the same rule here.
                plain = (
                    "app.supervisor",
                    "app.paths",
                    "app.updater",
                    "app.update_run",
                    "app.load_state",
                )
                own = name in plain or name.startswith("app.supervisor.")
                assert own or name.split(".")[0] in sys.stdlib_module_names, (source.name, name)


# ------------------------------------------------------------------ the computer is closing the app
APPS_AT_ONCE = ["stop watcher", "stop api", "stop worker"]


def test_a_hurried_stop_asks_the_apps_parts_together_and_then_the_servers() -> None:
    app = started()
    for part in app.parts.values():
        part.leaves_after = 1.0
    app.hurry_at = began = app.clock.time

    app.supervisor.stop()

    assert app.events == [*APPS_AT_ONCE, "stop redis", "stop database"]
    assert app["worker"].asked_at == began
    assert app.clock.time - began < core.HURRIED_WAIT + core.HURRIED_SERVERS_WAIT
    assert not app.supervisor.cut_off


def test_a_part_finishing_work_keeps_the_database_to_the_end() -> None:
    app = started()
    app["api"].leaves_after, app["api"].busy_for = 60.0, 60.0
    app.hurry_at = began = app.clock.time

    app.supervisor.stop()

    assert app.events == APPS_AT_ONCE  # no server is asked, and nothing is ended by force
    assert app.supervisor.cut_off
    assert app.clock.time - began <= core.HURRIED_WAIT + 0.2
    assert any("api" in line and "cut off" in line for line in app.said)


def test_a_part_that_is_only_slow_does_not_keep_the_database() -> None:
    app = started()
    app["worker"].leaves_after = None
    app.hurry_at = app.clock.time

    app.supervisor.stop()

    assert app.events == [*APPS_AT_ONCE, "stop redis", "stop database"]


def test_the_window_closed_during_a_stop_hurries_the_rest() -> None:
    app = started()
    app["watcher"].leaves_after = None
    app.hurry_at = began = app.clock.time + 2

    app.supervisor.stop()

    assert app.events == ["stop watcher", *APPS_AT_ONCE, "stop redis", "stop database"]
    assert app.clock.time - began < core.HURRIED_WAIT + core.HURRIED_SERVERS_WAIT + 0.5


# ------------------------------------------------------------------ sleep and a full drive
def test_after_a_sleep_earlier_failures_are_forgotten() -> None:
    app = started()
    for _ in range(core.GIVE_UP_AT - 1):
        app["worker"].code = 1
        assert app.watch(30)
    app.clock.time += 3600
    app["worker"].code = 1

    assert app.watch(30)

    assert app["worker"].code is None, "started again, not given up on"


def test_a_full_drive_stops_the_parts_that_work_on_their_own() -> None:
    app = started()
    app.free = core.DISK_STOP_BELOW - 1

    assert app.watch(600)

    assert app.events == ["stop watcher", "stop worker"]
    assert [line for line in app.said if "D: is full" in line and "Nothing was deleted" in line]
    assert len([line for line in app.said if "full" in line]) == 1, "said once"


def test_they_start_again_once_there_is_room_and_no_failure_is_counted() -> None:
    app = started()
    for _ in range(core.GIVE_UP_AT + 1):
        app.free = core.DISK_STOP_BELOW - 1
        assert app.watch(70)
        app.free = core.DISK_RESUME_AT
        assert app.watch(70)

    assert app["worker"].code is None and app["watcher"].code is None
    assert not [line for line in app.said if "is not started again" in line]


def test_a_drive_between_the_two_limits_does_not_start_and_stop_them() -> None:
    app = started()
    app.free = core.DISK_STOP_BELOW - 1
    assert app.watch(70)
    app.events.clear()
    app.free = core.DISK_RESUME_AT - 1

    assert app.watch(600)

    assert app.events == []


def test_a_nearly_full_drive_is_said_once_and_stops_nothing() -> None:
    app = started()
    app.free = core.DISK_WARN_BELOW - 1

    assert app.watch(600)

    assert app.events == []
    assert len([line for line in app.said if "nearly full" in line]) == 1


def test_the_screen_is_told_of_a_full_drive_once_and_of_the_room_again() -> None:
    app = started()
    app.free = core.DISK_STOP_BELOW - 1
    assert app.watch(300)
    app.free = core.DISK_RESUME_AT
    assert app.watch(300)

    assert app.full == ["D:", None]


def test_a_stop_during_a_look_checks_and_restarts_nothing_more() -> None:
    app = started()
    app["worker"].code = 1  # it would be started again at this look
    looked: list[str] = []

    def slow_check() -> bool:
        looked.append("database")
        app.stop_at = app.clock.time  # the window is closed while this check runs
        return True

    app["database"].healthy = slow_check  # type: ignore[method-assign]

    assert app.supervisor.tick()

    assert looked == ["database"]
    assert app.events == []


def test_the_asking_is_noted_before_the_stop_is_waited_for() -> None:
    noted: list[bool] = []
    closing = ending.Ending(lambda: noted.append(closing.asked.is_set()))
    closing.done.set()

    closing.hold()

    assert noted == [True]


def test_a_note_that_cannot_be_written_does_not_cut_the_stop_short() -> None:
    def closed_log() -> None:
        raise ValueError("I/O operation on closed file")

    closing = ending.Ending(closed_log)
    waited: list[float] = []
    closing.done.wait = waited.append  # type: ignore[method-assign,assignment]

    closing.hold()

    assert waited == [ending.GIVEN]
