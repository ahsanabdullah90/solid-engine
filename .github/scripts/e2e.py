"""The end-to-end run of full CI: start the app with its own launcher, test it, start it again.

Run from the repository with any Python 3.11+, on a throwaway machine only: it starts the app,
downloads the test browser and leaves the app's data behind. It refuses to run unless CI is set.

1. First start, with SolidEngine.bat on Windows (as a person does) and start.sh elsewhere.
2. The Playwright journey (frontend/e2e).
3. A clean stop, then a second start: it must keep its data and password and install nothing.
4. On Windows: stop.ps1 closes it, and so does closing its window, database and all.

With UPDATE_FROM=<commit> it tests a PC update instead: the app at that commit is started and
given made-up data with a move waiting for approval, the code is switched to this commit, and the
next start must run the new migrations, refresh the libraries, keep the data and carry out the
move when approved. It needs the full git history.

The app's logs and the screenshots are copied to E2E_ARTIFACTS for the run to keep. A file that
holds a password from .env is left out and fails the run. .env itself is never copied.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
LOGS = ROOT / ".solid_logs"
WINDOWS = sys.platform == "win32"
PLACEHOLDER = "solid_password"  # .env.example's, public: not a secret
READY_SECONDS = 600  # a first start installs the libraries


def say(text: str) -> None:
    print(f"[e2e] {text}", flush=True)


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as answer:  # this computer only
        return answer.read().decode("utf-8")


def ports() -> tuple[int, int]:
    try:
        chosen = json.loads((LOGS / "ports.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:  # an old version: it always used these
        return 8000, 5173
    return chosen["api_port"], chosen["ui_port"]


def api(path: str, data: dict | None = None):
    """Ask the running app, as its own screen does; data makes it a change."""
    request = urllib.request.Request(
        f"http://localhost:{ports()[0]}/api{path}",
        data=None if data is None else json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Solid-Request": "1"},
        method="GET" if data is None else "POST",
    )
    with urllib.request.urlopen(request, timeout=60) as answer:  # this computer only
        return json.loads(answer.read() or b"null")


def wait_for(what: str, look, seconds: int = 180):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = look()
        if found:
            return found
        time.sleep(2)
    raise SystemExit(f"Gave up waiting for {what}.")


def git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=ROOT, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def migrations(commit: str) -> set[str]:
    """The database revisions the code at a commit knows."""
    found = set()
    folder = "backend/alembic/versions"
    for path in git("ls-tree", "-r", "--name-only", commit, folder).splitlines():
        match = re.search(r'^revision[^=]*=\s*"([^"]+)"', git("show", f"{commit}:{path}"), re.M)
        if match:
            found.add(match.group(1))
    return found


class App:
    """The app as its launcher starts it."""

    def __init__(self, name: str, *, old_version: bool = False) -> None:
        LOGS.mkdir(exist_ok=True)
        self.log = LOGS / f"{name}.log"
        if WINDOWS and not old_version:
            command = ["cmd", "/c", "SolidEngine.bat"]
        elif WINDOWS:  # an old SolidEngine.bat may show popups that nobody can close
            command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"]
            command.append("& .\\start.ps1 -AppMode:$false; exit $LASTEXITCODE")
        else:
            command = ["bash", "start.sh", "--no-app"]
        say(f"starting the app ({name})")
        with self.log.open("wb") as out:
            self.process = subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                env={**os.environ, "SOLID_NO_POPUP": "1"},
            )
        self.wait_until_ready()

    def output(self) -> str:
        raw = self.log.read_bytes()
        return raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf-8", errors="replace")

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + READY_SECONDS
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise SystemExit(f"The launcher ended while starting:\n{self.output()}")
            said = re.search(r"is running at (http://localhost:\d+)", self.output())
            if said:
                api_port, _ = ports()
                try:
                    if '"pgvector"' in fetch(f"http://localhost:{api_port}/api/health"):
                        # An old version serves the screen on a port of its own (Vite).
                        self.url = said.group(1)
                        if "Solid Engine" not in fetch(self.url):
                            raise SystemExit(f"{self.url} does not serve the screen.")
                        return
                except OSError:
                    pass
            time.sleep(2)
        raise SystemExit(f"The app did not answer in {READY_SECONDS} s:\n{self.output()}")

    def stop(self) -> None:
        """Ask the launcher to stop, as the Stop button or Ctrl+C would, and check that it did."""
        say("stopping the app")
        if WINDOWS:
            (LOGS / "stop.request").touch()
        else:
            self.process.send_signal(signal.SIGTERM)
        self.process.wait(timeout=120)
        if "Stopped cleanly." not in self.output():
            raise SystemExit(f"The app did not stop cleanly:\n{self.output()}")


def npx(*arguments: str, app_url: str | None = None) -> None:
    program = shutil.which("npx.cmd" if WINDOWS else "npx")
    if program is None:
        raise SystemExit("npx was not found.")
    env = {**os.environ, **({"APP_URL": app_url} if app_url else {})}
    subprocess.run(
        [program, "--no-install", *arguments], cwd=ROOT / "frontend", env=env, check=True
    )


def env_fingerprint() -> str:
    return hashlib.sha256((ROOT / ".env").read_bytes()).hexdigest()


def watched_folders() -> set[str]:
    api_port, _ = ports()
    return {r["root_path"] for r in json.loads(fetch(f"http://localhost:{api_port}/api/roots"))}


def stop_with_script(app: App) -> None:
    """stop.ps1 (StopSolidEngine.bat) must ask the running app to stop, and wait until it has."""
    names = [p["name"] for p in json.loads((LOGS / "pids.json").read_text(encoding="utf-8-sig"))]
    if not {"supervisor", "fastapi", "arq", "watcher"} <= set(names):
        raise SystemExit(f"Not every part is written down: {names}")
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    done = subprocess.run(
        [*command, str(ROOT / "stop.ps1")],
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if "Solid Engine stopped." not in done.stdout or "Stopped fastapi" in done.stdout:
        raise SystemExit(f"stop.ps1 did not stop the app by asking:\n{done.stdout}{done.stderr}")
    app.process.wait(timeout=120)
    say("stop.ps1 closed the app")


def close_the_window() -> None:
    """Start once more and close the window: all of it has to stop, in the seconds Windows gives."""
    sys.path.insert(0, str(Path(__file__).parent))
    from pseudo_console import Terminal

    record = ROOT / ".solid_runtime" / "pgdata" / "postmaster.pid"
    log = LOGS / "supervisor.log"
    before = log.stat().st_size

    def since() -> str:
        return log.read_bytes()[before:].decode("utf-8", errors="replace")

    say("starting the app in a terminal of its own (launcher-window-closed)")
    app = Terminal(
        ["cmd", "/c", "SolidEngine.bat"],
        cwd=ROOT,
        env={**os.environ, "SOLID_NO_POPUP": "1"},
        log=LOGS / "launcher-window-closed.log",
    )
    wait_for("the app to run", lambda: "is running at" in since(), READY_SECONDS)
    if not record.is_file():
        raise SystemExit(f"The database is not where it is looked for: {record}")
    app.close()  # what the window's X does
    taken = "returned" if app.close_returned(5) else "had not returned after 5 s"
    say(f"the close request for the terminal of process {app.pid} {taken}")

    def stopped() -> str | None:
        said = since()
        return said if " Stopped" in said else None

    try:
        said = wait_for("the app to stop after its window was closed", stopped, 30)
    except SystemExit:
        first = "still runs" if app.poll() is None else f"ended with {app.poll()}"
        say(f"the program the terminal started {first}")
        subprocess.run(["tasklist", "/FI", "IMAGENAME eq python.exe", "/V"], check=False)
        raise
    app.wait(timeout=60)
    if "stopping at once" not in said or "Stopped cleanly." not in said:
        raise SystemExit(f"Closing the window did not stop the app in order:\n{said}")
    wait_for("the database to be gone", lambda: not record.is_file(), 30)
    say(f"closing the window stopped the app:\n{said}")


def update_copies() -> list[Path]:
    """The verified copies of the database made before an update changed it."""
    found = ROOT.glob(".solid_runtime/before-update/*/db_snapshots/*.dump")
    return sorted(c for c in found if not c.name.endswith(".unverified.dump"))


def check_words() -> None:
    """With the app's own Python, so its database settings are the ones asked."""
    python = ROOT / "backend" / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
    script = Path(__file__).with_name("check_words.py")
    subprocess.run([str(python), str(script)], cwd=ROOT, check=True)


def run() -> None:
    app = App("launcher-first-start")
    try:
        check_words()
        npx("playwright", "install", *([] if WINDOWS else ["--with-deps"]), "chromium")
        npx("playwright", "test", app_url=app.url)
        folders, settings_before = watched_folders(), env_fingerprint()
    finally:
        app.stop()

    app = App("launcher-second-start")
    try:
        if "Updating the" in app.output() or "Building the screens" in app.output():
            raise SystemExit(f"The second start installed or built again:\n{app.output()}")
        if env_fingerprint() != settings_before:
            raise SystemExit("The second start changed .env (the database password lives there).")
        if not folders or watched_folders() != folders:
            raise SystemExit("The second start did not keep the watched folders.")
        if update_copies():
            raise SystemExit(f"A new database was copied before its update: {update_copies()}")
        say("the second start kept its data and password, and installed nothing")
        if WINDOWS:
            stop_with_script(app)
    finally:
        app.stop()
    if WINDOWS:
        close_the_window()


def give_made_up_data() -> tuple[Path, str]:
    """A watched folder with a file in it and a move that waits for the owner's approval."""
    scratch = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    folder = Path(tempfile.mkdtemp(prefix="solid-update-", dir=scratch))
    (folder / "filed").mkdir()
    (folder / "trip report.txt").write_text("Notes from a made-up site visit.", encoding="utf-8")
    root = api("/roots", {"name": "Before the update", "root_path": str(folder)})
    category = api("/categories", {"name": "Papers from before the update"})
    api(
        "/rules",
        {
            "name": "Invoices from before the update",
            "filename_glob": "invoice*",
            "target_type": "CATEGORY",
            "target_id": category["id"],
            "auto_move_folder": str(folder / "filed"),
        },
    )
    (folder / "invoice 7.txt").write_text("A made-up invoice for planks.", encoding="utf-8")
    api(f"/roots/{root['id']}/reconcile", {})

    def proposed() -> list:
        api("/workload/run-now", {})  # a round already under way does not see the new file
        return api("/proposals")

    proposal = wait_for("the move to be proposed", proposed)[0]
    return folder, proposal["id"]


def set_a_copy_aside(folder: Path) -> dict:
    """Resolve a pair of equal files, so that one is in quarantine; its row in the queue."""
    for name in ("copy one.txt", "copy two.txt"):
        (folder / name).write_text("The same made-up words, twice.", encoding="utf-8")
    root = next(r for r in api("/roots") if r["root_path"] == str(folder))
    api(f"/roots/{root['id']}/reconcile", {})
    group = wait_for("the pair of copies", lambda: api("/duplicates"))[0]
    api(f"/duplicates/{group['id']}/resolve", {})
    return api("/quarantine/queue")["items"][0]


def check_still_set_aside(before: dict) -> None:
    items = {i["asset_id"]: i for i in api("/quarantine/queue")["items"]}
    after = items.get(before["asset_id"])
    if after is None:
        raise SystemExit("The update lost a file that was in quarantine.")
    then, now = (datetime.fromisoformat(i["quarantined_at"]) for i in (before, after))
    if abs((now - then).total_seconds()) > 60:
        raise SystemExit(f"The update changed the quarantine date from {then} to {now}.")


def database_copies() -> list[str]:
    return sorted(p.name for p in (ROOT / ".solid_runtime").glob("pgdata.before-4a*"))


def ask_for_database_files(value: str) -> None:
    """Set DB_FILES in .env, as a person going back to the earlier database files would."""
    env = ROOT / ".env"
    lines = env.read_text(encoding="utf-8-sig").splitlines()
    lines = [line for line in lines if not line.startswith("DB_FILES=")]
    env.write_text("\n".join([*lines, f"DB_FILES={value}"]) + "\n", encoding="utf-8")


def back_and_forward(folder: Path, set_aside: dict) -> None:
    """After the switch of database files: go back to the earlier ones, then forward again."""
    for value, name in (("pgserver", "launcher-old-database-files"), ("", "launcher-forward")):
        ask_for_database_files(value)
        app = App(name)
        try:
            if str(folder) not in watched_folders():
                raise SystemExit(f"With DB_FILES={value!r} the watched folder is gone.")
            check_still_set_aside(set_aside)
            if database_copies() != ["pgdata.before-4a"]:
                raise SystemExit(f"Expected one copy of the database, found {database_copies()}.")
        finally:
            app.stop()
    say("the data stayed with the earlier database files and after going forward again")


def app_python() -> str:
    return str(ROOT / "backend" / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python"))


def backend(*arguments: str) -> None:
    """Run something with the app's own Python, in its backend folder."""
    subprocess.run([app_python(), *arguments], cwd=ROOT / "backend", check=True)


def keep_row_tool() -> tuple[Path, Path]:
    """The row script and the file it writes to, outside the checkout that is about to change."""
    scratch = Path(tempfile.mkdtemp(prefix="solid-rows-", dir=os.environ.get("RUNNER_TEMP")))
    shutil.copy(Path(__file__).with_name("update_rows.py"), scratch / "update_rows.py")
    return scratch / "update_rows.py", scratch / "before.json"


def go_back_with_the_command(old: str) -> str:
    """What the person does: the command puts the copy from before the update back and names
    the version to check out, which is then checked out."""
    done = subprocess.run(
        [app_python(), "scripts/go_back.py"],
        cwd=ROOT / "backend",
        input="go back\nyes\n",
        capture_output=True,
        text=True,
        check=False,
    )
    say(done.stdout)
    named = re.search(r"git checkout ([0-9a-f]{7,40})", done.stdout)
    if done.returncode != 0 or named is None:
        raise SystemExit(f"Going back did not work:\n{done.stdout}\n{done.stderr}")
    if migrations(named[1]) != migrations(old):
        raise SystemExit(f"The command named a version with other database steps: {named[1]}")
    git("checkout", "--quiet", named[1])
    return named[1]


def go_back_and_forward(old: str, new: str, tool: Path, before: Path, folder: Path) -> None:
    """The older version opens the database again once the newer steps are undone, and then the
    update goes on top of it a second time. No row that was there before the update is lost."""
    older = go_back_with_the_command(old)
    try:
        app = App("launcher-gone-back", old_version=True)
        try:
            backend(str(tool), "check", str(before))
            if str(folder) not in watched_folders():
                raise SystemExit("Going back lost the watched folder.")
        finally:
            app.stop()
    finally:
        git("checkout", "--quiet", new)
    app = App("launcher-updated-again")
    try:
        backend(str(tool), "check", str(before))
    finally:
        app.stop()
    say(f"went back to {older} and forward again with every row still there")


def expected_messages(old: str, new: str) -> list[str]:
    """What the launcher has to say: only for the parts that are not the same in both versions."""
    changed = git("diff", "--name-only", old, new).splitlines()
    parts = {
        "Updating the Python libraries": ("backend/pyproject.toml", "backend/constraints.txt"),
        "Updating the screen libraries": ("frontend/package-lock.json",),
        "Building the screens": ("frontend/src/",),
    }
    return [say_so for say_so, paths in parts.items() if any(n.startswith(paths) for n in changed)]


def update_from(old: str) -> None:
    new = git("rev-parse", "HEAD")
    runtime_module = "backend/app/services/local_runtime.py"
    switches = WINDOWS and "SWITCH_RECORD" not in git("show", f"{old}:{runtime_module}")
    added = migrations(new) - migrations(old)
    say(f"starting from {old}; the update adds the migrations {sorted(added) or 'none'}")
    tool, before = keep_row_tool()
    git("checkout", "--quiet", old)
    try:
        app = App("launcher-old-version", old_version=True)
        try:
            folder, proposal = give_made_up_data()
            set_aside = set_a_copy_aside(folder)
            api("/projects", {"name": "Project from before the update"})
            backend(str(tool), "fill-old")
            backend(str(tool), "save", str(before))
            settings_before = env_fingerprint()
        finally:
            app.stop()
    finally:
        git("checkout", "--quiet", new)

    app = App("launcher-updated")
    try:
        output = app.output()
        for wanted in expected_messages(old, new):
            if wanted not in output:
                raise SystemExit(f"The update did not say '{wanted}':\n{output}")
        logs = output + "".join(
            p.read_text(encoding="utf-8", errors="replace") for p in LOGS.glob("*.log")
        )
        for revision in added:
            if f"-> {revision}" not in logs:
                raise SystemExit(f"The migration {revision} did not run:\n{output}")
        if env_fingerprint() != settings_before:
            raise SystemExit("The update changed .env (the database password lives there).")
        if str(folder) not in watched_folders():
            raise SystemExit("The update lost the watched folder.")
        if proposal not in {p["id"] for p in api("/proposals")}:
            raise SystemExit("The update lost the move that waited for approval.")
        check_still_set_aside(set_aside)
        backend(str(tool), "check", str(before))
        if added:
            backend(str(tool), "check-copy", str(before), str(update_copies()[0]))
        backend(str(tool), "fill-new")
        api(f"/proposals/{proposal}/decide", {"approved": True})
        wait_for("the approved move", (folder / "filed" / "invoice 7.txt").is_file, 60)
        say("the update kept the data and carried out the move that waited")
        if added and len(update_copies()) != 1:
            raise SystemExit(f"Not one copy before the migrations: {update_copies()}\n{output}")
        if switches and database_copies() != ["pgdata.before-4a"]:
            raise SystemExit(f"The update made no copy of the database:\n{output}")
    finally:
        app.stop()
    if switches:
        back_and_forward(folder, set_aside)
    elif added:
        go_back_and_forward(old, new, tool, before, folder)


def passwords() -> list[str]:
    env = ROOT / ".env"
    if not env.is_file():
        return []
    found = []
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        if name.strip() in ("DATABASE_URL", "REDIS_URL"):
            found.append(urlsplit(value.strip().strip('"')).password)
    return [p for p in found if p and p != PLACEHOLDER]


def keep_logs(target: Path, show: bool) -> bool:
    """Copy logs and screenshots for the run to keep; False when one held a password.

    With show (the run failed) the end of each log also goes to the job's own output.
    """
    secrets = [p.encode(encoding) for p in passwords() for encoding in ("utf-8", "utf-16-le")]
    files = [*LOGS.glob("*.log"), *(ROOT / ".solid_runtime" / "logs").glob("*.log")]
    files += [p for p in (LOGS / "e2e").rglob("*") if p.is_file()]
    clean = True
    for path in files:
        content = path.read_bytes()
        if any(secret in content for secret in secrets):
            say(f"NOT kept, it holds a password: {path.relative_to(ROOT)}")
            clean = False
            continue
        copy = target / path.relative_to(ROOT).as_posix().replace(".solid_", "solid_")
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(content)
        if show and path.suffix == ".log" and content:
            encoding = "utf-16" if content.startswith(b"\xff\xfe") else "utf-8"
            lines = content.decode(encoding, errors="replace").splitlines()[-40:]
            say(f"---- end of {path.relative_to(ROOT).as_posix()}")
            print("\n".join(lines).encode("ascii", "replace").decode(), flush=True)
    return clean


def main() -> int:
    if not os.environ.get("CI"):
        say(
            "Refused: this is for a throwaway CI machine. It would fill your own app with test data."
        )
        return 2
    target = Path(os.environ.get("E2E_ARTIFACTS") or ROOT / ".solid_logs" / "e2e-artifacts")
    old = os.environ.get("UPDATE_FROM", "")
    passed = False
    try:
        if old:
            update_from(old)
        else:
            run()
        passed = True
    finally:
        clean = keep_logs(target, show=not passed)
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
