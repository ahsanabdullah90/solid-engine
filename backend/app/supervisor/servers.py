"""The database and Redis as parts. The caller says where their programs and data are.

The database is told to stop fast (it finishes writing) and, as ``kill``, to shut down at once.
Its one process is never ended by force: the others would go on without it.
"""

from __future__ import annotations

import contextlib
import signal
import socket
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from app.supervisor import logs, process

_ASK_WAIT = 5.0  # seconds for a health question


def _exe(folder: Path, name: str) -> str:
    return str(folder / (f"{name}.exe" if sys.platform == "win32" else name))


def _run(*command: str, timeout: float) -> int:
    """No pipes: a server started by the command would hold them open."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(
        command,
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        timeout=timeout,
    ).returncode


def database_answers(binaries: Path, port: int) -> bool:
    ready = _exe(binaries, "pg_isready")
    return _run(ready, "-h", "localhost", "-p", str(port), "-q", timeout=_ASK_WAIT * 2) == 0


# Without it an error's DETAIL line quotes values, a file's path for example, into the log.
QUIET = ("-c", "log_error_verbosity=terse")


class WindowsDatabase:
    """Started through ``pg_ctl``, which drops administrator rights the server refuses to run with.

    ``pg_ctl`` leaves once the server is up. The server stays in the supervisor's job.
    """

    name = "database"

    def __init__(
        self, binaries: Path, data: Path, port: int, *, log: Path, options: Sequence[str] = ()
    ) -> None:
        self.log = str(log)
        self._binaries, self._data, self._port = binaries, data, port
        self._options = " ".join(
            ["-p", str(port), "-c", "listen_addresses=localhost", *QUIET, *options]
        )
        self._starter: subprocess.Popen[bytes] | None = None

    def _ctl(self, *args: str) -> list[str]:
        return [_exe(self._binaries, "pg_ctl"), "-D", str(self._data), *args]

    def _running(self) -> bool:
        return _run(*self._ctl("status"), timeout=30) == 0

    def _starting(self) -> bool:
        return self._starter is not None and self._starter.poll() is None

    def start(self) -> None:
        if self._starting() or self._running():
            raise OSError("the earlier database is still running")
        Path(self.log).parent.mkdir(parents=True, exist_ok=True)
        logs.roll_if_due(Path(self.log))  # the server writes it itself: only now can it be moved
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._starter = subprocess.Popen(
            self._ctl("-o", self._options, "-l", self.log, "-w", "-t", "300", "start"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )

    def exit_code(self) -> int | None:
        try:
            if self._starting() or self._running():
                return None
        except (OSError, subprocess.TimeoutExpired):  # a busy PC: not knowing means running
            return None
        return (self._starter.returncode or 0) if self._starter else 0

    def healthy(self) -> bool:
        return database_answers(self._binaries, self._port)

    def finishing(self) -> str | None:
        return None

    def refusal(self) -> str | None:
        return None

    def ask_to_stop(self) -> None:
        _run(*self._ctl("stop", "-m", "fast", "-W"), timeout=30)

    def kill(self) -> None:
        if self._starter is not None and self._starter.poll() is None:
            self._starter.kill()  # first, so that no server comes up after the stop below
            self._starter.wait(30)
        _run(*self._ctl("stop", "-m", "immediate", "-w", "-t", "30"), timeout=60)
        if self._running():
            raise OSError("the database is still running")


def database(
    binaries: Path, data: Path, port: int, *, log: Path, options: Sequence[str] = ()
) -> process.Program | WindowsDatabase:
    """``options`` are further server settings, as they would follow on its command line."""
    if sys.platform == "win32":
        return WindowsDatabase(binaries, data, port, log=log, options=options)
    command = [_exe(binaries, "postgres"), "-D", str(data), "-p", str(port)]
    return process.Program(
        "database",
        [*command, "-c", "listen_addresses=localhost", *QUIET, *options],
        log=log,
        healthy=lambda: database_answers(binaries, port),
        stop=lambda server: server.send_signal(signal.SIGINT),  # fast
        kill=lambda server: server.send_signal(signal.SIGQUIT),  # immediate
        parent_death=signal.SIGINT,
    )


def _command(words: Sequence[str]) -> bytes:
    """One command as Redis reads it, whatever characters its words hold."""
    message = f"*{len(words)}\r\n".encode()
    for word in words:
        raw = word.encode("utf-8")
        message += b"$%d\r\n%s\r\n" % (len(raw), raw)
    return message


def redis_says(port: int, password: str, *words: str) -> str:
    """Send one command and return the first line of the answer ("" when it just closes)."""
    with (
        socket.create_connection(("127.0.0.1", port), timeout=_ASK_WAIT) as server,
        server.makefile("rb") as answers,
    ):
        if password:
            # Answered before the command goes: a server that shuts down at once sends no more.
            server.sendall(_command(["AUTH", password]))
            if not answers.readline().startswith(b"+OK"):
                raise OSError("Redis did not accept the password")
        server.sendall(_command(words))
        return answers.readline().decode("utf-8", "replace").strip()


def redis(
    server: str,
    data: Path,
    port: int,
    *,
    log: Path,
    password: str = "",
    options: Sequence[str] = (),
) -> process.Program:
    """The password goes in through its input: never on a command line or into a file."""
    escaped = password.replace("\\", "\\\\").replace('"', '\\"')
    command = [server, "-", "--bind", "127.0.0.1", "-::1", "--port", str(port)]

    def shut_down(running: subprocess.Popen[bytes]) -> None:
        if sys.platform == "win32":
            with contextlib.suppress(ConnectionError):  # it may close before it is read
                redis_says(port, password, "SHUTDOWN")
        else:
            running.send_signal(signal.SIGTERM)

    data.mkdir(parents=True, exist_ok=True)
    return process.Program(
        "redis",
        [*command, *options],
        log=log,
        healthy=lambda: redis_says(port, password, "PING") == "+PONG",
        cwd=data,
        send=f'requirepass "{escaped}"\n' if password else "\n",
        stop=shut_down,
        parent_death=signal.SIGTERM,
    )


def free_port(first: int = 8000) -> int | None:
    """The app's usual port when it is free, so that the screen stays where it was opened.
    Only tries to bind on this computer: nothing is sent anywhere."""
    for port in range(first, first + 20):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    return None
