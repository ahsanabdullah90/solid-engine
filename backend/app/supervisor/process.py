"""A part that is one program the supervisor starts itself."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from app.supervisor import logs, tie

GONE_WITHIN = 30.0  # seconds a program closed by force gets to be gone
REFUSED = "SOLID_REFUSED "  # before the words of a part that will not run (scripts/run_app.py)
_LONGEST_LINE = 8192  # bytes kept of a line that has not ended yet
_OUTPUT_ENDS_WITHIN = 2.0  # seconds; a program it started may hold the output open
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)  # Windows has one way to close a program

Stop = Callable[["subprocess.Popen[bytes]"], None]


def close_the_pipe(process: subprocess.Popen[bytes]) -> None:
    """The stop signal for the app's own parts: their input ends.

    It needs no console, unlike CTRL_BREAK, leaves no file behind, and a supervisor that dies
    closes it too.
    """
    if process.stdin and not process.stdin.closed:
        process.stdin.close()


def close_the_tree(process: subprocess.Popen[bytes]) -> None:
    """By force, together with what the program started."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            check=False,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=GONE_WITHIN,
        )
    else:
        os.killpg(process.pid, signal.SIGKILL)  # its own session, so the group is its own


class Program:
    def __init__(
        self,
        name: str,  # a key of core.RULES
        command: Sequence[str],
        *,
        log: Path,
        healthy: Callable[[], bool],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        status: Path | None = None,  # where it says what it is finishing
        send: str = "",  # written to its input after the start, which then ends
        stop: Stop = close_the_pipe,
        kill: Stop = close_the_tree,
        parent_death: int = KILL,  # Linux: the signal it gets when the supervisor dies
    ) -> None:
        self.name, self.log = name, str(log)
        self._command = list(command)
        self._log_file = logs.Log(log)
        self._reader: threading.Thread | None = None
        self._line = b""  # what has come of the line it is writing
        self._refused: str | None = None
        self._healthy = healthy
        self._cwd, self._env = cwd, None if env is None else dict(env)
        self._status = status
        self._send = send
        self._stop, self._kill = stop, kill
        self._parent_death = parent_death
        self._process: subprocess.Popen[bytes] | None = None

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    def start(self) -> None:
        # Never a second one beside one that would not close: two could work on the same files.
        if self._process is not None and self._process.poll() is None:
            raise OSError(f"the earlier {self.name} is still running")
        if self._status:
            self._status.unlink(missing_ok=True)  # what the run before said no longer holds
        self._line, self._refused = b"", None
        self._log_file.write(b"")  # it is there from the start, for whoever is told to read it
        self._process = subprocess.Popen(
            tie.command(self._command, self._parent_death),
            cwd=self._cwd,
            env=self._env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **tie.options(),
        )
        assert self._process.stdout
        self._reader = logs.read_into(self._process.stdout, self._keep)
        if self._send and self._process.stdin:
            self._process.stdin.write(self._send.encode("utf-8"))
            self._process.stdin.close()

    def _keep(self, output: bytes) -> None:
        self._log_file.write(output)
        *lines, rest = (self._line + output).split(b"\n")
        self._line = rest[-_LONGEST_LINE:]
        for line in lines:  # whatever it prints before or after, or earlier on the same line
            _, mark, words = line.partition(REFUSED.encode())
            if mark:
                self._refused = words.decode("utf-8", "replace").rstrip("\r")

    def exit_code(self) -> int | None:
        return None if self._process is None else self._process.poll()

    def refusal(self) -> str | None:
        """The words it gave for not running, once it has ended."""
        if self._process is None or self._process.poll() is None:
            return None
        if self._reader:
            self._reader.join(_OUTPUT_ENDS_WITHIN)  # so that its last words are in
        return self._refused

    def healthy(self) -> bool:
        return self._healthy()

    def finishing(self) -> str | None:
        if not self._status:
            return None
        try:
            doing = json.loads(self._status.read_text(encoding="utf-8")).get("finishing")
        except (OSError, ValueError):
            return None
        return str(doing) if doing else None

    def ask_to_stop(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._stop(self._process)

    def kill(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        self._kill(self._process)
        try:
            self._process.wait(GONE_WITHIN)
        except subprocess.TimeoutExpired as exc:
            raise OSError(f"the {self.name} is still running") from exc
        if self._reader:
            self._reader.join(_OUTPUT_ENDS_WITHIN)
