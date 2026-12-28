"""Start the parts in order, watch them, restart them, stop them.

Nothing here starts a real program: a Part does that.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

CHECK_EVERY = 5.0
# Seconds to wait before the 1st, 2nd, 3rd and 4th restart within the window.
RESTART_DELAYS = (0.0, 1.0, 2.0, 4.0)
GIVE_UP_AT = len(RESTART_DELAYS) + 1  # failures within the window
FAILURE_WINDOW = 600.0
STOP_WAIT = 20.0  # seconds a part gets to leave before it is closed
FINISHING_WAIT = 120.0  # the most a stop waits for a part that is finishing work on a file


@dataclass(frozen=True)
class Rules:
    essential: bool  # the app is no use without it: giving up on it stops the app
    hung_after: float  # seconds without a health sign before it counts as hung
    ready_within: float = 0.0  # seconds the start waits for its first health sign; 0 = no wait


RULES = {
    "database": Rules(essential=True, hung_after=60, ready_within=300),  # may be recovering
    "redis": Rules(essential=True, hung_after=60, ready_within=60),
    "api": Rules(essential=True, hung_after=120, ready_within=180),
    # A busy worker or watcher is not a hung one: they are restarted only after ten minutes.
    "worker": Rules(essential=False, hung_after=600),
    "watcher": Rules(essential=False, hung_after=600),
    "screen": Rules(essential=True, hung_after=60, ready_within=60),
}
STOP_ORDER = ("screen", "watcher", "api", "worker", "redis", "database")


class Part(Protocol):
    name: str  # a key of RULES
    log: str  # where a person looks when it fails

    def start(self) -> None:
        """Start the program. Raises OSError when it cannot."""

    def exit_code(self) -> int | None:
        """None while the program runs."""

    def healthy(self) -> bool: ...

    def finishing(self) -> str | None:
        """What it is in the middle of and should not be cut off, in plain words."""

    def ask_to_stop(self) -> None: ...

    def kill(self) -> None:
        """Close the program by force. Returns once it is gone."""


class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


@dataclass
class _Watched:
    part: Part
    rules: Rules
    started: bool = False  # start() worked and stop() has not dealt with it yet
    ok: bool = False  # showed a health sign since it was last started
    last_sign: float = 0.0
    restart_at: float | None = None
    given_up: bool = False
    failures: list[float] = field(default_factory=list)


class Supervisor:
    def __init__(
        self,
        parts: Sequence[Part],  # in the order to start them
        *,
        say: Callable[[str], None],
        stop_requested: Callable[[], bool] = lambda: False,
        clock: Clock | None = None,
    ) -> None:
        self._watched = [_Watched(part, RULES[part.name]) for part in parts]
        self._say = say
        self._stop_requested = stop_requested
        self._clock = clock or SystemClock()

    def run(self) -> int:
        """Run the app until a stop is asked for (0) or it cannot go on (1)."""
        try:
            if not self.start():
                return 1
            while not self._stop_requested():
                if not self.tick():
                    return 1
                self._clock.sleep(CHECK_EVERY)
            return 0
        finally:
            self.stop()

    def start(self) -> bool:
        """Start the parts in order. False when one the app cannot do without did not come up."""
        for watched in self._watched:
            if self._stop_requested():
                break
            why = None if self._launch(watched) else "could not be started"
            why = why or self._wait_until_ready(watched)
            if why is None:
                continue
            if watched.rules.essential:
                self._say(f"The {watched.part.name} {why}. See {watched.part.log}.")
                return False
            self._failed(watched, why)
        return True

    def tick(self) -> bool:
        """One look at every part. False when the app cannot go on."""
        waiting_on_earlier = False
        for watched in self._watched:
            if not watched.given_up and not self._look_at(watched, waiting_on_earlier):
                return False
            # Do not call a later part hung while one it depends on is not answering.
            waiting_on_earlier |= watched.rules.essential and not watched.ok
        return True

    def stop(self) -> None:
        """Stop what was started, the database last."""
        by_name = {watched.part.name: watched for watched in self._watched}
        for name in STOP_ORDER:
            watched = by_name.get(name)
            if watched is None or not watched.started:
                continue
            try:
                self._stop_one(watched.part)
            except OSError as exc:  # the others still have to be stopped
                self._say(f"The {name} could not be stopped: {exc}")
            watched.started = False

    # ------------------------------------------------------------------ one part
    def _look_at(self, watched: _Watched, waiting_on_earlier: bool) -> bool:
        part, now = watched.part, self._clock.now()
        if watched.restart_at is not None:
            if now < watched.restart_at or self._launch(watched):
                return True
            return self._failed(watched, "could not be started")
        code = part.exit_code()
        if code is not None:
            return self._failed(watched, f"ended with code {code}")
        if part.healthy():
            watched.ok, watched.last_sign = True, now
            return True
        watched.ok = False
        if waiting_on_earlier:
            watched.last_sign = now
        elif now - watched.last_sign >= watched.rules.hung_after:
            part.kill()
            return self._failed(watched, "stopped answering and was closed")
        return True

    def _launch(self, watched: _Watched) -> bool:
        watched.ok = False
        watched.last_sign = self._clock.now()
        try:
            watched.part.start()
        except OSError as exc:
            self._say(f"The {watched.part.name} could not be started: {exc}")
            watched.started = False
            return False
        watched.started, watched.restart_at = True, None
        return True

    def _wait_until_ready(self, watched: _Watched) -> str | None:
        """Why the part did not come up, or None."""
        deadline = self._clock.now() + watched.rules.ready_within
        while watched.rules.ready_within and not self._stop_requested():
            if watched.part.exit_code() is not None:
                return "ended while starting"
            if watched.part.healthy():
                watched.ok, watched.last_sign = True, self._clock.now()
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
            self._say(
                f"The {name} {why}. It failed {GIVE_UP_AT} times in "
                f"{FAILURE_WINDOW / 60:.0f} minutes and is not started again. See {log}."
            )
            return not watched.rules.essential
        delay = RESTART_DELAYS[len(watched.failures) - 1]
        watched.restart_at = now + delay
        when = f"in {delay:.0f} seconds" if delay else "now"
        self._say(f"The {name} {why}. Starting it again {when}. See {log}.")
        return True

    def _stop_one(self, part: Part) -> None:
        if part.exit_code() is not None:
            return
        part.ask_to_stop()
        asked = self._clock.now()
        deadline, told = asked + STOP_WAIT, None
        while part.exit_code() is None:
            now = self._clock.now()
            doing = part.finishing()
            if doing:  # time to finish, then the usual time to leave; never past the limit
                deadline = min(asked + FINISHING_WAIT, now + STOP_WAIT)
                if doing != told:
                    self._say(f"The {part.name} is finishing: {doing}")
                    told = doing
            if now >= deadline:
                self._say(f"The {part.name} did not stop in time and was closed.")
                part.kill()
                return
            self._clock.sleep(0.2)
