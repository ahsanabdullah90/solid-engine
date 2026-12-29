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

    print("OEM code page:", ctypes.windll.kernel32.GetOEMCP())
    number = 0
    # Names short enough to be an 8.3 name already, as most first names are.
    for name in ("Zoë", "José", "Zoë Ali", "صارف"):
        (BASE / name).mkdir(parents=True, exist_ok=True)
        print(f"short name of {name!a}: {short(BASE / name)!a}")
        for way in ("long", "short"):
            for prog in (None, name):
                number += 1
                write = short if way == "short" else str
                user = BASE / name / f"user{number}"
                (user / "Local").mkdir(parents=True, exist_ok=True)
                bin_dir = write(programs(prog, pinned))
                data = write(user / "Local") + "\\data"
                label = f"{name!a} by {way} names, programs {prog!a}"
                log = BASE / "logs" / f"{number}.log"
                code, said = initdb(bin_dir, data)
                report(f"{label}: initdb", code == 0, f"exit {code} {said}")
                if code == 0:
                    report(f"{label}: starts", *starts(bin_dir, data, log))


if __name__ == "__main__":
    main()
