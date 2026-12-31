"""Start the parts in order, watch them, restart them, stop them.

Nothing here starts a real program: a Part does that.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

CHECK_EVERY = 5.0
STOP_SEEN_WITHIN = 0.5  # seconds until a stop that is asked for is acted on
SLEPT_AFTER = 30.0  # two readings of the clock further apart than this: the PC slept
# Seconds to wait before the 1st, 2nd, 3rd and 4th restart within the window.
RESTART_DELAYS = (0.0, 1.0, 2.0, 4.0)
GIVE_UP_AT = len(RESTART_DELAYS) + 1  # failures within the window
FAILURE_WINDOW = 600.0
STOP_WAIT = 20.0  # seconds a part gets to leave before it is closed
DATABASE_STOP_WAIT = 60.0  # a slow drive needs the time to write the database's data
FINISHING_WAIT = 120.0  # the most a stop waits for a part that is finishing work on a file
# When Windows is ending the app (window closed, sign-out) it gives a few seconds for all of it.
HURRIED_WAIT = 3.0  # seconds the app's own parts get
HURRIED_SERVERS_WAIT = 1.0  # and then the database and Redis
# Free space on the drives the app writes to.
DISK_CHECK_EVERY = 60.0
DISK_WARN_BELOW = 1024**3
DISK_STOP_BELOW = 200 * 1024**2  # the parts that work on their own are stopped
DISK_RESUME_AT = 400 * 1024**2  # and started again: higher, so that they do not flap
WORKS_ON_ITS_OWN = ("watcher", "worker")


@dataclass(frozen=True)
class Rules:
    essential: bool  # the app is no use without it: giving up on it stops the app
    hung_after: float  # seconds without a health sign before it counts as hung
    ready_within: float = 0.0  # seconds the start waits for its first health sign; 0 = no wait
    stop_wait: float = STOP_WAIT


RULES = {
    "database": Rules(  # may be recovering
        essential=True, hung_after=60, ready_within=300, stop_wait=DATABASE_STOP_WAIT
    ),
    "redis": Rules(essential=True, hung_after=60, ready_within=60),
    "api": Rules(essential=True, hung_after=120, ready_within=240),
    "move": Rules(essential=True, hung_after=120, ready_within=240),  # runs alone
    # A busy worker or watcher is not a hung one: they are restarted only after ten minutes.
    "worker": Rules(essential=False, hung_after=600),
    "watcher": Rules(essential=False, hung_after=600),
}
APP_PARTS = ("watcher", "api", "worker", "move")
SERVERS = ("redis", "database")
STOP_ORDER = (*APP_PARTS, *SERVERS)


class Part(Protocol):
    name: str  # a key of RULES
    log: str  # where a person looks when it fails

    def start(self) -> None:
        """Start the program. Raises OSError when it cannot."""

    def exit_code(self) -> int | None:
        """None while the program runs, and when that cannot be told."""

    def refusal(self) -> str | None:
        """Why it would not run, when it said so before it ended. It is not started again."""

    def healthy(self) -> bool:
        """A worker finishing work on a file is healthy for as long as that work moves on."""

    def finishing(self) -> str | None:
        """What it is in the middle of and should not be cut off, in plain words."""

    def ask_to_stop(self) -> None: ...

    def kill(self) -> None:
        """Close the program by force. Returns once it is gone.

        For the database this is its own immediate shutdown, never ending the one process.
        """


class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class _Awake:
    """The time the supervisor was there to see.

    On Windows the clock runs on while a laptop sleeps: on waking, every part that did not answer
    at once would be hours overdue, and a stop in progress long past its wait.
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._last = clock.now()
        self._slept = 0.0
        self._woke = False

    def now(self) -> float:
        real = self._clock.now()
        if real - self._last > SLEPT_AFTER:
            self._slept += real - self._last - CHECK_EVERY
            self._woke = True
        self._last = real
        return real - self._slept

    def sleep(self, seconds: float) -> None:
        self._clock.sleep(seconds)

    def woke(self) -> bool:
        """Once after each sleep of the PC."""
        woke, self._woke = self._woke, False
        return woke


@dataclass
class _Watched:
    part: Part
    rules: Rules
    started: bool = False  # start() worked and stop() has not dealt with it yet
    ok: bool = False  # answered the last time it was asked
    answered: bool = False  # has answered since it was last started
    last_sign: float = 0.0
    restart_at: float | None = None
    given_up: bool = False
    paused: bool = False  # stopped because a drive is full
    failures: list[float] = field(default_factory=list)


class Supervisor:
    def __init__(
        self,
        parts: Sequence[Part],  # in the order to start them
        *,
        say: Callable[[str], None],
        stop_requested: Callable[[], bool] = lambda: False,
        clock: Clock | None = None,
        alert: Callable[[str], None] = lambda _text: None,  # what a person has to see
        before: Mapping[str, Callable[[], str | None]] | None = None,
        up: Callable[[], None] = lambda: None,  # once, when the start is done
        looked: Callable[[], None] = lambda: None,  # after each look at the parts
        hurried: Callable[[], bool] = lambda: False,  # the computer is ending the app
        free_space: Callable[[], tuple[int, str] | None] = lambda: None,  # least free, and where
        full_drive: Callable[[str | None], None] = lambda _where: None,  # for the screen
    ) -> None:
        """``before`` names work to do before a part is started the first time, by that part's
        name; it returns why it failed, and then the app does not start."""
        self._watched = [_Watched(part, RULES[part.name]) for part in parts]
        self._say = say
        self._alert = alert
        self._before = dict(before or {})
        self._up, self._looked = up, looked
        self._hurried = hurried
        self._free_space, self._full_drive = free_space, full_drive
        self._next_disk_check = 0.0
        self._disk_warned = False
        self.cut_off = False  # a hurried stop ran out of time
        self._stop_requested = stop_requested
        self._clock = _Awake(clock or SystemClock())

    def run(self) -> int:
        """Run the app until a stop is asked for (0) or it cannot go on (1)."""
        try:
            if not self.start():
                return 1
            if not self._stop_requested():
                self._up()
                self._looked()
            while not self._stop_requested():
                if not self.tick():
                    return 1
                self._looked()
                self._rest()
            return 0
        finally:
            self.stop()

    def start(self) -> bool:
        """Start the parts in order. False when one the app cannot do without did not come up."""
        for watched in self._watched:
            if self._stop_requested():
                break
            step = self._before.get(watched.part.name)
            if step and (failed := step()):
                if self._stop_requested():
                    break  # the step was cut short by the stop
                self._tell(failed)
                return False
            why = None if self._launch(watched) else "could not be started"
            why = why or self._wait_until_ready(watched)
            if why is None:
                continue
            if refused := self._refusal(watched.part):
                if not self._refused(watched, refused):
                    return False
            elif watched.rules.essential:
                self._tell(f"The {watched.part.name} {why}. See {watched.part.log}.")
                return False
            else:
                self._failed(watched, why)
        return True

    def tick(self) -> bool:
        """One look at every part. False when the app cannot go on."""
        self._clock.now()  # notices a sleep before anything is judged
        if self._clock.woke():
            self._after_sleep()
        self._look_at_the_disk()
        waiting_on_earlier = False
        for watched in self._watched:
            # A check can take seconds, and a closed window leaves only a few: stop looking,
            # and start nothing again, as soon as a stop is asked for.
            if self._stop_requested():
                break
            if watched.given_up or watched.paused:
                continue
            if not self._look_at(watched, waiting_on_earlier):
                return False
            # Do not call a later part hung while one it depends on is not answering.
            waiting_on_earlier |= watched.rules.essential and not watched.ok
        return True

    def stop(self) -> None:
        """Stop what was started, the database last."""
        by_name = {watched.part.name: watched for watched in self._watched}
        for name in STOP_ORDER:
            if self._hurried():
                self._stop_at_once(by_name)
                return
            watched = by_name.get(name)
            if watched is None or not watched.started:
                continue
            try:
                self._stop_one(watched)
            except Exception as exc:  # whatever one part raises, the database is still reached
                self._say(f"The {name} could not be stopped: {exc}")
                self._close(watched.part)
            watched.started = self._hurried() and self._exit_code(watched.part) is None
        if self._hurried():  # asked during the last one
            self._stop_at_once(by_name)

    def _stop_at_once(self, by_name: Mapping[str, _Watched]) -> None:
        """The computer gives a few seconds: ask the app's parts all together, then the servers.

        A part still finishing work on a file keeps the database for as long as the computer
        allows: what is cut off then, the database recovers at the next start.
        """
        self._say("The app is being closed by the computer: stopping at once.")
        until = self._clock.now() + HURRIED_WAIT
        left = self._ask_together(by_name, APP_PARTS, until)
        if busy := [part for part in left if part.finishing()]:
            self.cut_off = True
            names = ", ".join(part.name for part in busy)
            self._say(f"Still busy when the time ran out: {names}. It is cut off.")
            return
        if self._ask_together(by_name, SERVERS, until + HURRIED_SERVERS_WAIT):
            self.cut_off = True

    def _ask_together(
        self, by_name: Mapping[str, _Watched], names: Sequence[str], until: float
    ) -> list[Part]:
        """Ask these parts to stop and wait for all of them. Returns those still there."""
        running = [
            by_name[name].part
            for name in names
            if name in by_name
            and by_name[name].started
            and self._exit_code(by_name[name].part) is None
        ]
        for part in running:
            try:
                part.ask_to_stop()
            except Exception as exc:
                self._say(f"The {part.name} could not be stopped: {exc}")
        while running and self._clock.now() < until:
            self._clock.sleep(0.1)
            running = [part for part in running if self._exit_code(part) is None]
        return running

    def _after_sleep(self) -> None:
        """Nothing from before the sleep counts against a part: each gets its full time again."""
        now = self._clock.now()
        for watched in self._watched:
            watched.last_sign = now
            watched.failures.clear()

    def _look_at_the_disk(self) -> None:
        """A full drive stops the worker and the watcher, which write on their own. The database
        and the screen stay, so that a person can make room. Nothing is deleted."""
        now = self._clock.now()
        if now < self._next_disk_check:
            return
        self._next_disk_check = now + DISK_CHECK_EVERY
        try:
            found = self._free_space()
        except OSError:  # a drive that cannot be asked: judged at the next look
            return
        if found is None:
            return
        free, where = found
        by_name = {watched.part.name: watched for watched in self._watched}
        own = [by_name[name] for name in WORKS_ON_ITS_OWN if name in by_name]  # watcher first
        if free < DISK_STOP_BELOW:
            if running := [w for w in own if not w.paused]:
                self._tell(
                    f"The drive {where} is full ({free // 1024**2} MB free). Reading and "
                    "sorting files is stopped until there is room. Nothing was deleted."
                )
                for watched in running:
                    self._pause(watched)
                self._full_drive(where)
                self._disk_warned = True
            return
        if free >= DISK_RESUME_AT and any(w.paused for w in own):
            self._say(f"There is room on {where} again: reading and sorting go on.")
            self._full_drive(None)
            for watched in own:
                if watched.paused:
                    watched.paused = False
                    if not watched.given_up and not self._launch(watched):
                        self._failed(watched, "could not be started")
        if free >= DISK_WARN_BELOW:
            self._disk_warned = False
        elif not self._disk_warned:
            self._disk_warned = True
            self._tell(f"The drive {where} is nearly full ({free // 1024**2} MB free).")

    def _pause(self, watched: _Watched) -> None:
        """Stop a part without counting it as a failure."""
        if watched.started:
            try:
                self._stop_one(watched)
            except Exception as exc:
                self._say(f"The {watched.part.name} could not be stopped: {exc}")
                self._close(watched.part)
            watched.started = self._exit_code(watched.part) is None
        watched.paused, watched.ok, watched.restart_at = True, False, None

    # ------------------------------------------------------------------ one part
    def _look_at(self, watched: _Watched, waiting_on_earlier: bool) -> bool:
        part, now = watched.part, self._clock.now()
        if watched.restart_at is not None:
            if now < watched.restart_at or self._launch(watched):
                return True
            return self._failed(watched, "could not be started")
        code = self._exit_code(part)
        if code is not None:
            if refused := self._refusal(part):
                return self._refused(watched, refused)
            return self._failed(watched, f"ended with code {code}")
        if self._answers(part):
            watched.ok, watched.answered, watched.last_sign = True, True, now
            return True
        watched.ok = False
        limit = watched.rules.hung_after
        if not watched.answered:  # still coming up, after a crash perhaps: as long as at a start
            limit = max(limit, watched.rules.ready_within)
        if waiting_on_earlier:
            watched.last_sign = now
        elif now - watched.last_sign >= limit:
            closed = self._close(part)
            return self._failed(
                watched, "stopped answering and was closed" if closed else "stopped answering"
            )
        return True

    def _exit_code(self, part: Part) -> int | None:
        try:
            return part.exit_code()
        except Exception:  # not knowing means it is taken to be running
            return None

    def _refusal(self, part: Part) -> str | None:
        try:
            return part.refusal()
        except Exception:  # then it is a failure like any other
            return None

    def _refused(self, watched: _Watched, why: str) -> bool:
        """It said it will not run: trying again would get the same answer."""
        watched.ok, watched.given_up, watched.restart_at = False, True, None
        self._tell(why)
        return not watched.rules.essential

    def _tell(self, text: str) -> None:
        self._say(text)
        self._alert(text)

    def _rest(self) -> None:
        """Until the next look, or a stop."""
        until = self._clock.now() + CHECK_EVERY
        while self._clock.now() < until and not self._stop_requested():
            self._clock.sleep(STOP_SEEN_WITHIN)

    def _answers(self, part: Part) -> bool:
        try:
            return part.healthy()
        except Exception:  # a check that cannot be made is not a health sign
            return False

    def _close(self, part: Part) -> bool:
        try:
            part.kill()
        except Exception as exc:
            self._say(f"The {part.name} could not be closed: {exc}")
            return False
        return True

    def _launch(self, watched: _Watched) -> bool:
        watched.ok = watched.answered = False
        watched.last_sign = self._clock.now()
        try:
            watched.part.start()
        except Exception as exc:
            self._say(f"The {watched.part.name} could not be started: {exc}")
            # An earlier one that would not close is still there, and a stop must still reach it.
            watched.started = watched.started and self._exit_code(watched.part) is None
            return False
        watched.started, watched.restart_at = True, None
        return True

    def _wait_until_ready(self, watched: _Watched) -> str | None:
        """Why the part did not come up, or None."""
        deadline = self._clock.now() + watched.rules.ready_within
        while watched.rules.ready_within and not self._stop_requested():
            if self._exit_code(watched.part) is not None:
                return "ended while starting"
            if self._answers(watched.part):
                watched.ok, watched.answered, watched.last_sign = True, True, self._clock.now()
                break
            if self._clock.now() >= deadline:
                return f"did not answer within {watched.rules.ready_within:.0f} seconds"
            self._clock.sleep(0.2)
        return None

    def _failed(self, watched: _Watched, why: str) -> bool:
        """Plan the restart, or give up. False when the app cannot go on."""
        now = self._clock.now()
        watched.ok = False
        watched.failures = [t for t in watched.failures if now - t < FAILURE_WINDOW] + [now]
        name, log = watched.part.name, watched.part.log
        if len(watched.failures) >= GIVE_UP_AT:
            watched.given_up, watched.restart_at = True, None
            self._tell(
                f"The {name} {why}. It failed {GIVE_UP_AT} times in "
                f"{FAILURE_WINDOW / 60:.0f} minutes and is not started again. See {log}."
            )
            return not watched.rules.essential
        delay = RESTART_DELAYS[len(watched.failures) - 1]
        watched.restart_at = now + delay
        when = f"in {delay:.0f} seconds" if delay else "now"
        self._say(f"The {name} {why}. Starting it again {when}. See {log}.")
        return True

    def _stop_one(self, watched: _Watched) -> None:
        part, wait = watched.part, watched.rules.stop_wait
        if self._exit_code(part) is not None:
            return
        part.ask_to_stop()
        asked = self._clock.now()
        deadline, told = asked + wait, None
        while self._exit_code(part) is None:
            if self._hurried():
                return  # the rest is asked all together
            now = self._clock.now()
            doing = part.finishing()
            if doing:  # time to finish, then the usual time to leave; never past the limit
                deadline = min(asked + FINISHING_WAIT, now + wait)
                if doing != told:
                    self._say(f"The {part.name} is finishing: {doing}")
                    told = doing
            if now >= deadline:
                self._say(f"The {part.name} did not stop in time and was closed.")
                part.kill()
                return
            self._clock.sleep(0.2)
