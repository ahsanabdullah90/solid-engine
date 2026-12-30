"""Update the installed app from package files, as a person would, and break it on purpose.

    python .github/scripts/update_windows.py <built folder> <Setup.exe>

For a throwaway Windows machine that ``install_windows.py`` ran on. Packages of later versions are
made from the built folder: one with a new database step, one that does not start. Then: a good
update, a broken one (the app goes back, with the old database), a cut in the middle of the swap,
and another update. After each the watched folders, keys, settings and vault files are the same.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_windows
from install_windows import PASSPHRASE, connections, digest, processes, watch_connections
from smoke_windows import ask, running_port, show_logs, wait

VERSIONS = Path("backend/alembic/versions")


def head_revision(versions: Path) -> str:
    """The one revision no other one follows."""
    found, followed = set(), set()
    for path in versions.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if mine := re.search(r'^revision\s*(?::[^=]*)?=\s*["\']([^"\']+)["\']', text, re.M):
            found.add(mine[1])
        if before := re.search(r"^down_revision\s*(?::[^=]*)?=(.*)$", text, re.M):
            followed.update(re.findall(r'["\']([^"\']+)["\']', before[1]))
    heads = found - followed
    if len(heads) != 1:
        raise SystemExit(f"The database steps have {len(heads)} ends: {sorted(heads)}")
    return heads.pop()


def add_step(folder: Path, revision: str) -> None:
    """A new database step: a table that is there only if it ran."""
    versions = folder / VERSIONS
    (versions / f"{revision}.py").write_text(
        "from alembic import op\n\n"
        f'revision = "{revision}"\ndown_revision = "{head_revision(versions)}"\n'
        "branch_labels = None\ndepends_on = None\n\n\n"
        f'def upgrade() -> None:\n    op.execute("create table {revision} (id integer)")\n\n\n'
        f'def downgrade() -> None:\n    op.execute("drop table {revision}")\n',
        encoding="utf-8",
    )


def break_the_start(folder: Path) -> None:
    main = folder / "backend/app/main.py"
    text = main.read_text(encoding="utf-8")
    main.write_text(text + '\nraise RuntimeError("broken on purpose")\n', encoding="utf-8")
    for compiled in main.parent.glob("__pycache__/main.*.pyc"):
        compiled.unlink()  # our own copy: the old compiled file would be used


def variant(built: Path, work: Path, number: str, *changes) -> Path:
    """The package of a later version, made from the built folder."""
    folder = work / f"built-{number}"
    shutil.copytree(built, folder)
    note = {"installed": True, "version": f"{number}+test"}
    (folder / "installed.json").write_text(json.dumps(note) + "\n", encoding="utf-8")
    for change in changes:
        change(folder)
    out = work / f"releases-{number}"
    pack_windows.pack(folder, out, number)
    shutil.rmtree(folder)  # our own copy
    return next(out.glob("*-full.nupkg"))


class App:
    def __init__(self, env: dict[str, str], scratch: Path) -> None:
        appdata = Path(os.environ["LOCALAPPDATA"])
        self.install, self.data = appdata / "SolidEngine", appdata / "SolidEngineData"
        self.env, self.scratch = env, scratch
        self.log = self.data / ".solid_logs" / "supervisor.log"

    def said(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace") if self.log.is_file() else ""

    def version(self) -> str:
        try:
            note = (self.install / "current" / "installed.json").read_text(encoding="utf-8-sig")
            return str(json.loads(note)["version"]).split("+")[0]
        except (OSError, ValueError, KeyError):
            return ""  # the folder is being swapped

    def journal(self) -> dict:
        try:
            return json.loads((self.data / "updates" / "journal.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def start(self) -> None:
        subprocess.run(
            [str(self.install / "current" / "SolidEngine.exe"), "--no-window"],
            env=self.env,
            check=True,
            timeout=60,
        )

    def port(self, seen: int) -> str:
        """The port of a start later than the first ``seen`` letters of the log."""
        return wait("the app to run", lambda: running_port(self.said()[seen:]), 900)

    def update(self, package: Path, sha256: str | None = None) -> int:
        current = self.install / "current"
        command = [
            str(current / "python" / "python.exe"),
            str(current / "backend" / "scripts" / "run_app.py"),
            "update",
            str(package),
            sha256 or digest(package),
        ]
        done = subprocess.run(command, cwd=self.scratch, env=self.env, check=False, timeout=900)
        return done.returncode

    def ask_as_the_card_does(self, package: Path, sha256: str) -> None:
        """What the API leaves behind: a request, then the stop. The supervisor runs the update,
        from inside its own job, which ``Update.exe`` has to get out of."""
        updates = self.data / "updates"
        updates.mkdir(exist_ok=True)
        (updates / "result.json").unlink(missing_ok=True)  # our own, from an earlier step
        request = {"package": str(package), "sha256": sha256}
        (updates / "request.json").write_text(json.dumps(request), encoding="utf-8")
        (self.data / ".solid_logs" / "stop.request").write_text("stop", encoding="utf-8")

    def refusal(self) -> str:
        try:
            note = self.data / "updates" / "result.json"
            return str(json.loads(note.read_text(encoding="utf-8"))["text"])
        except (OSError, ValueError, KeyError):
            return ""

    def kept(self, port: str) -> dict:
        """What an update must not change."""
        roots = json.loads(ask(port, "/api/roots"))
        ask(port, "/api/vault/unlock", {"passphrase": PASSPHRASE, "ttl_seconds": 600})
        items = json.loads(ask(port, "/api/vault/items"))
        secrets = self.data / "backend" / ".solid_cache" / "secrets"
        env_file = self.data / ".env"
        return {
            "watched": sorted((r["id"], r["root_path"], r["local_only"]) for r in roots),
            "vault": sorted((i["original_filename"], i["vault_path"]) for i in items),
            "vault files": sorted(
                (p.name, digest(p)) for p in self.scratch.rglob("*.sldvlt") if p.is_file()
            ),
            "keys": sorted((p.name, digest(p)) for p in secrets.rglob("*") if p.is_file()),
            "settings": sorted(env_file.read_text(encoding="utf-8").splitlines()),
        }


def cut_the_swap(install: Path) -> subprocess.Popen:
    """Wait for ``Update.exe`` of this install, give it a moment, then end everything in it."""
    script = (
        f"$root = '{install}\\'; $end = (Get-Date).AddMinutes(10); "
        "while ((Get-Date) -lt $end) { "
        "$u = Get-Process Update -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Path -and $_.Path.StartsWith($root, 'OrdinalIgnoreCase') }; "
        "if ($u) { Start-Sleep -Milliseconds 700; Get-Process | "
        "Where-Object { $_.Path -and $_.Path.StartsWith($root, 'OrdinalIgnoreCase') } | "
        "Stop-Process -Force -ErrorAction SilentlyContinue; Write-Output 'cut'; break } "
        "Start-Sleep -Milliseconds 100 }"
    )
    return subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        stdout=subprocess.PIPE,
        text=True,
    )


def exercise(built: Path, setup: Path, work: Path) -> None:
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
    env["SOLID_NO_POPUP"] = "1"
    app = App(env, work)
    watched = work / "watched"
    watched.mkdir()
    (watched / "harbour.txt").write_text("the invoice for the harbour works", encoding="utf-8")
    (watched / "secret.txt").write_text("to be sealed in the vault", encoding="utf-8")
    first = pack_windows.version()
    major, minor, patch = (int(part) for part in first.split("."))
    good, bad, cut, later = (f"{major}.{minor}.{patch + n}" for n in (1, 2, 3, 4))

    print("Making the later packages...", flush=True)
    step = lambda folder: add_step(folder, "update_probe")  # noqa: E731
    packages = {
        good: variant(built, work, good, step),
        bad: variant(
            built, work, bad, step, lambda f: add_step(f, "update_probe_two"), break_the_start
        ),
        cut: variant(built, work, cut, step),
        later: variant(built, work, later, step),
    }

    watch_connections([app.install / "Update.exe", app.install / "current/python/python.exe"])
    since = datetime.now(UTC)
    # A fresh install, with the data the install test left moved out of the way.
    if app.data.exists():
        app.data.rename(app.data.with_name("SolidEngineData.of-the-install-test"))
    subprocess.run([str(setup), "--silent"], env=env, check=True, timeout=900)
    wait("the program", (app.install / "current" / "SolidEngine.exe").is_file, 120)
    try:
        seen = len(app.said())
        app.start()
        port = app.port(seen)
        root = json.loads(ask(port, "/api/roots", {"name": "Test", "root_path": str(watched)}))
        ask(port, f"/api/roots/{root['id']}/reconcile", {})
        ask(port, "/api/vault/unlock", {"passphrase": PASSPHRASE, "ttl_seconds": 600})

        def listed() -> str | None:
            rows = json.loads(ask(port, "/api/vault/candidates"))
            return next((r["asset_id"] for r in rows if r["filename"] == "secret.txt"), None)

        asset = wait("the file to be listed", listed, 300)
        ask(port, "/api/vault/seal", {"asset_id": asset, "passphrase_again": PASSPHRASE})
        before = app.kept(port)

        def arrived(seen: int, number: str, state: str) -> str:
            wait(
                f"version {number}, {state}",
                lambda: app.version() == number and app.journal().get("state") == state,
                900,
            )
            port = app.port(seen)
            now = app.kept(port)
            if changed := [name for name in before if before[name] != now[name]]:
                raise SystemExit(f"Changed by the update: {changed}")
            return port

        if app.update(packages[good], "0" * 64) == 0 or app.version() != first:
            raise SystemExit("A wrong fingerprint was not refused.")

        seen = len(app.said())
        app.ask_as_the_card_does(packages[good], "0" * 64)
        wait("the refusal", app.refusal, 600)
        app.port(seen)  # the app is back
        if app.version() != first:
            raise SystemExit("A refused request changed the version.")
        print("A refused request brought the app back.", flush=True)

        seen = len(app.said())
        app.ask_as_the_card_does(packages[good], digest(packages[good]))
        arrived(seen, good, "accepted")
        if "-> update_probe" not in app.said()[seen:]:
            raise SystemExit("The new database step did not run.")
        print(f"Updated to {good}.", flush=True)

        if app.update(packages[good]) == 0:
            raise SystemExit("The same version was not refused.")

        seen = len(app.said())
        if app.update(packages[bad]) != 0:
            raise SystemExit("The broken update was refused at the start.")
        arrived(seen, good, "gone_back")
        if not app.journal().get("database_restored"):
            raise SystemExit("The old database was not put back.")
        print(f"The broken {bad} went back to {good}.", flush=True)

        seen = len(app.said())
        cutter = cut_the_swap(app.install)
        try:
            app.update(packages[cut])
            out, _ = cutter.communicate(timeout=660)
        finally:
            if cutter.poll() is None:
                cutter.kill()
        print(f"Cut in the swap: {'yes' if 'cut' in out else 'Update.exe was too quick'}.")
        wait("everything to end", lambda: not processes(app.install), 300)
        seen = len(app.said())
        app.start()
        app.port(seen)
        now, state = app.version(), app.journal().get("state")
        if (now, state) not in ((good, "gone_back"), (cut, "accepted")):
            raise SystemExit(f"After the cut: version {now}, {state}.")
        arrived(seen, now, state)
        print(f"After the cut: version {now}, {state}.", flush=True)

        seen = len(app.said())
        if app.update(packages[later]) != 0:
            raise SystemExit("The update after going back was refused.")
        arrived(seen, later, "accepted")
        print(f"Updated to {later}.", flush=True)

        app_stop = app.install / "current"
        subprocess.run(
            [
                str(app_stop / "python/python.exe"),
                str(app_stop / "backend/scripts/run_app.py"),
                "stop",
            ],
            cwd=work,
            env=env,
            check=True,
            timeout=600,
        )
    except BaseException:
        show_logs(app.data)
        print(f"Version {app.version()!r}, journal {app.journal()}", flush=True)
        raise

    if sent := connections(since, ("\\appdata\\local\\solidengine\\",)):
        raise SystemExit("Something tried to leave this computer:\n" + "\n".join(sent[:30]))
    print("Nothing tried to leave this computer.", flush=True)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or sys.platform != "win32" or not os.environ.get("CI"):
        print(__doc__)
        return 2
    work = Path(tempfile.gettempdir()).resolve() / f"solid-update-{os.getpid()}"
    work.mkdir()
    exercise(Path(argv[0]).resolve(), Path(argv[1]).resolve(), work)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
