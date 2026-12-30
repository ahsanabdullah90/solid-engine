"""Start the folder ``build_windows.py`` made as a PC with nothing else would, and use it once.

    python .github/scripts/smoke_windows.py <built folder>

A copy of the folder is started by its SolidEngine.exe, with an empty LOCALAPPDATA, a PATH of only the Windows folders (no
Python, Node, Git or PostgreSQL of this machine) and no internet. It serves the page, reads a text
file from a watched folder and stops, and writes nothing into its program folder. For a throwaway
machine: it starts the app. Standard library only.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

READY_SECONDS = 600
# Kept from this machine's environment; everything else, PATH and PYTHON* too, is left out.
KEPT = (
    "ALLUSERSPROFILE COMMONPROGRAMFILES COMMONPROGRAMFILES(X86) COMPUTERNAME COMSPEC "
    "NUMBER_OF_PROCESSORS OS PATHEXT PROCESSOR_ARCHITECTURE PROGRAMDATA PROGRAMFILES "
    "PROGRAMFILES(X86) SYSTEMDRIVE SYSTEMROOT USERNAME WINDIR"
).split()


def environment(home: Path) -> dict[str, str]:
    env = {name: value for name, value in os.environ.items() if name.upper() in KEPT}
    windows = os.environ["SYSTEMROOT"]
    env["PATH"] = os.pathsep.join([rf"{windows}\System32", windows, rf"{windows}\System32\Wbem"])
    for name in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP"):
        folder = home / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        env[name] = str(folder)
    env["SOLID_NO_POPUP"] = "1"
    # No internet: anything that tries to download goes to a port nobody listens on.
    env["HTTP_PROXY"] = env["HTTPS_PROXY"] = "http://127.0.0.1:9"
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    return env


def snapshot(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


def ask(port: str, path: str, data: dict | None = None):
    request = urllib.request.Request(
        f"http://localhost:{port}{path}",
        data=None if data is None else json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Solid-Request": "1"},
        method="GET" if data is None else "POST",
    )
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open(request, timeout=60) as answer:  # this computer only
        return answer.read().decode("utf-8")


def show_logs(data: Path) -> None:
    """The end of each log, without passwords. Never .env."""
    for log in sorted(data.rglob("*.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"(://[^:/\s]*:)[^@\s]+@", r"\1***@", text)
        print(f"--- {log.name}\n" + "\n".join(text.splitlines()[-60:]), flush=True)


def wait(what: str, look, seconds: int):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := look():
            return found
        time.sleep(2)
    raise SystemExit(f"Gave up waiting for {what}.")


def running_port(said: str) -> str | None:
    """The port of an app that says it runs. A new installed app first asks whether to bring an
    old copy's data: the answer here is to start fresh."""
    if found := re.search(r"is running at http://localhost:(\d+)", said):
        return found[1]
    if asking := re.search(r"waiting for your answer at http://localhost:(\d+)", said):
        with contextlib.suppress(OSError):  # busy, or already gone on to start: asked again
            ask(asking[1], "/api/move/fresh", {"confirmed": True})
    return None


def smoke(built: Path, scratch: Path) -> None:
    program = scratch / "program"
    shutil.copytree(built, program)
    home = scratch / "home"
    watched = scratch / "watched"
    watched.mkdir(parents=True)
    (watched / "harbour.txt").write_text("the invoice for the harbour works", encoding="utf-8")
    env = environment(home)
    command = [str(program / "python" / "python.exe"), str(program / "backend/scripts/run_app.py")]
    log = Path(env["LOCALAPPDATA"]) / "SolidEngineData" / ".solid_logs" / "supervisor.log"
    before = snapshot(program)

    def said() -> str:
        return log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""

    def stop() -> int:
        return subprocess.run(
            [*command, "stop"], cwd=scratch, env=env, check=False, timeout=600
        ).returncode

    try:
        # As a shortcut does it. The launcher ends at once and the app goes on.
        subprocess.run(
            [str(program / "SolidEngine.exe"), "--no-window"],
            cwd=scratch,
            env=env,
            check=True,
            timeout=60,
        )

        def running() -> str | None:
            if re.search(r" Stopped(\.| cleanly\.)", said()):
                raise SystemExit("The app ended while starting.")
            return running_port(said())

        port = wait("the app to run", running, READY_SECONDS)
        print("The app runs.", flush=True)
        if "Solid Engine" not in ask(port, "/"):
            raise SystemExit("The page is not served.")
        root = json.loads(ask(port, "/api/roots", {"name": "Smoke", "root_path": str(watched)}))

        ask(port, f"/api/roots/{root['id']}/reconcile", {})  # the files already there

        def read() -> bool:
            counts = json.loads(ask(port, "/api/roots/file-counts")).get(root["id"], {})
            return counts.get("read", 0) >= 1

        wait("the text file to be read", read, 300)
        print("The text file was read.", flush=True)
        if stop() != 0 or "Stopped cleanly." not in said():
            raise SystemExit("The app did not stop cleanly.")
        print("The app stopped cleanly.", flush=True)
    except BaseException:
        show_logs(home)
        stop()  # ours: nothing is left running on the machine
        raise
    changed = sorted(set(before.items()) ^ set(snapshot(program).items()))
    if changed:
        raise SystemExit(f"The app wrote into its program folder: {[n for n, _ in changed][:10]}")
    print("Nothing was written into the program folder.", flush=True)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or sys.platform != "win32" or not os.environ.get("CI"):
        print(__doc__)
        return 2
    # Not tempfile.mkdtemp: it closes its folder to all but the owner, who on the runner is the
    # administrators' group, and PostgreSQL gives that group up before it starts.
    scratch = Path(tempfile.gettempdir()).resolve() / f"solid-smoke-{os.getpid()}"
    scratch.mkdir()
    try:
        smoke(Path(argv[0]).resolve(), scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)  # our own folder
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
