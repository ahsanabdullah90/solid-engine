"""Temporary: which part of PostgreSQL fails under a folder with non-English letters on Windows?

Removed again once the result is known.
"""

from __future__ import annotations

import ctypes
import locale
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import local_runtime

LATIN, URDU = "zoë", "صارف"
BASE = Path(os.environ.get("PROBE_BASE", "C:/names probe"))  # the system drive: short names


def short(path: Path) -> str:
    buffer = ctypes.create_unicode_buffer(1000)
    got = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1000)
    return buffer.value if got else f"<error {ctypes.GetLastError()}>"


def run(*command: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    # Not captured by a pipe: a server started by pg_ctl would hold it open.
    with tempfile.TemporaryFile() as out:
        code = subprocess.run(
            command, stdout=out, stderr=subprocess.STDOUT, env=env, timeout=240, check=False
        ).returncode
        out.seek(0)
        text = out.read().decode("utf-8", "replace").strip()
    return code, " | ".join(text.splitlines()[-4:])


def programs(under: str | None, pinned: Path) -> Path:
    """The programs' bin folder, copied under a folder of that name when asked."""
    folder = pinned
    if under:
        folder = BASE / under / "programs"
        if not folder.exists():
            shutil.copytree(pinned, folder)
    return folder / "pixeltable_pgserver" / "pginstall" / "bin"


def initdb(bin_dir: str, data: str, env=None) -> tuple[int, str]:
    return run(
        f"{bin_dir}\\initdb.exe", "-D", data, "-U", "probe", "-A", "trust", "-E", "UTF8", env=env
    )


def starts(bin_dir: str, data: str, log: Path, env=None) -> tuple[bool, str]:
    """Start the server, make the vector extension and ask it something."""
    ctl = f"{bin_dir}\\pg_ctl.exe"
    code, said = run(
        ctl, "-D", data, "-l", str(log), "-o", "-p 55999 -c listen_addresses=localhost",
        "-w", "-t", "60", "start", env=env,
    )  # fmt: skip
    if code:
        tail = log.read_text(encoding="utf-8", errors="replace")[-300:] if log.exists() else ""
        return False, f"{said} {tail}"
    asked = (
        "import asyncio, asyncpg\n"
        "async def go():\n"
        "    c = await asyncpg.connect('postgresql://probe@localhost:55999/postgres')\n"
        "    await c.execute('CREATE EXTENSION IF NOT EXISTS vector')\n"
        "    await c.execute('CREATE TABLE IF NOT EXISTS t (v vector(3))')\n"
        "    print(await c.fetchval(\"SELECT '[1,2,3]'::vector\"))\n"
        "asyncio.run(go())\n"
    )
    code, said = run(sys.executable, "-c", asked)
    run(ctl, "-D", data, "-m", "fast", "-w", "stop", env=env)
    return code == 0, said


def report(name: str, ok: bool, said: str) -> None:
    print(f"RESULT {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f" :: {said[-500:]}"))


def as_user(folder: Path, write) -> dict[str, str]:
    """The environment of a person whose user folder is this one."""
    env = dict(os.environ)
    for name, sub in (("USERPROFILE", ""), ("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local"),
                      ("TEMP", "Temp"), ("TMP", "Temp")):  # fmt: skip
        (folder / sub).mkdir(parents=True, exist_ok=True)
        env[name] = write(folder / sub)
    return env


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    pinned = local_runtime.download_postgres(BASE / "plain" / "pinned")
    print("ANSI code page:", ctypes.windll.kernel32.GetACP(), locale.getpreferredencoding(False))
    (BASE / "logs").mkdir(parents=True, exist_ok=True)
    for command in (("fsutil", "8dot3name", "query", "C:"), ("whoami", "/groups")):
        print(command[0], run(*command)[1])

    for name in (None, LATIN, URDU):
        if name:
            (BASE / name).mkdir(parents=True, exist_ok=True)
            print(f"short name of the {name!a} folder: {short(BASE / name)!a}")

    number = 0
    for prog in (None, LATIN, URDU):
        for data_under in (None, LATIN, URDU):
            number += 1
            label = f"programs {prog!a}, new database {data_under!a}"
            bin_dir = str(programs(prog, pinned))
            data = BASE / (data_under or "plain") / f"data{number}"
            data.parent.mkdir(parents=True, exist_ok=True)
            log = BASE / "logs" / f"{number}.log"
            code, said = initdb(bin_dir, str(data))
            report(f"{label}: initdb", code == 0, f"exit {code} {said}")
            if code == 0:
                report(f"{label}: starts", *starts(bin_dir, str(data), log))

    # A database made in an English folder, then found under another one: by its long path.
    for prog in (None, LATIN, URDU):
        for data_under in (LATIN, URDU):
            number += 1
            made = BASE / "plain" / f"made{number}"
            code, said = initdb(str(programs(None, pinned)), str(made))
            if code:
                report("control initdb", False, said)
                continue
            data = BASE / data_under / f"moved{number}"
            shutil.move(made, data)
            label = f"programs {prog!a}, EXISTING database {data_under!a} by its long path"
            log = BASE / "logs" / f"{number}.log"
            report(label, *starts(str(programs(prog, pinned)), str(data), log))

    # Through the short names, as the app would call them, with the user folder of that name.
    for name in (LATIN, URDU):
        for prog in (None, name):
            number += 1
            user = BASE / name / f"user{number}"
            env = as_user(user, short)
            bin_dir = short(programs(prog, pinned))
            data = user / "Local" / "data"
            data.parent.mkdir(parents=True, exist_ok=True)
            short_data = short(data.parent) + "\\data"  # initdb makes the folder itself
            label = f"programs {prog!a}, all through short names under {name!a}"
            print(f"{label}: data is {short_data!a}")
            log = BASE / "logs" / f"{number}.log"
            code, said = initdb(bin_dir, short_data, env=env)
            report(f"{label}: initdb", code == 0, f"exit {code} {said}")
            if code == 0:
                report(f"{label}: starts", *starts(bin_dir, short_data, log, env=env))


if __name__ == "__main__":
    main()
