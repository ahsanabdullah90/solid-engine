"""The end-to-end run of full CI: start the app with its own launcher, test it, start it again.

Run from the repository with any Python 3.11+, on a throwaway machine only: it starts the app,
downloads the test browser and leaves the app's data behind.

1. First start, with start.ps1 on Windows and start.sh elsewhere.
2. The Playwright journey (frontend/e2e).
3. A clean stop, then a second start: it must keep its data and password and install nothing.

The app's logs and the screenshots are copied to E2E_ARTIFACTS for the run to keep. A file that
holds a password from .env is left out and fails the run. .env itself is never copied.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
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
    chosen = json.loads((LOGS / "ports.json").read_text(encoding="utf-8-sig"))
    return chosen["api_port"], chosen["ui_port"]


class App:
    """The app as its launcher starts it."""

    def __init__(self, name: str) -> None:
        LOGS.mkdir(exist_ok=True)
        self.log = LOGS / f"{name}.log"
        if WINDOWS:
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
            if "is running at" in self.output():
                api_port, ui_port = ports()
                try:
                    if '"pgvector"' in fetch(f"http://localhost:{api_port}/api/health"):
                        fetch(f"http://localhost:{ui_port}")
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


def run() -> None:
    app = App("launcher-first-start")
    try:
        # TRIAL ONLY until @playwright/test is in package.json.
        stamp = ROOT / "frontend" / "node_modules" / "solid-libs.sha256"
        kept = stamp.read_text(encoding="utf-8")
        npm = shutil.which("npm.cmd" if WINDOWS else "npm")
        subprocess.run([npm, "install", "--no-save", "@playwright/test@1.66.1"], cwd=ROOT / "frontend", check=True)
        stamp.write_text(kept, encoding="utf-8")
        npx("playwright", "install", *([] if WINDOWS else ["--with-deps"]), "chromium")
        npx("playwright", "test", app_url=f"http://localhost:{ports()[1]}")
        folders, settings_before = watched_folders(), env_fingerprint()
    finally:
        app.stop()

    app = App("launcher-second-start")
    try:
        if "Updating the" in app.output():
            raise SystemExit(f"The second start installed libraries again:\n{app.output()}")
        if env_fingerprint() != settings_before:
            raise SystemExit("The second start changed .env (the database password lives there).")
        if not folders or watched_folders() != folders:
            raise SystemExit("The second start did not keep the watched folders.")
        say("the second start kept its data and password, and installed nothing")
    finally:
        app.stop()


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


def keep_logs(target: Path) -> bool:
    """Copy logs and screenshots for the run to keep; False when one held a password."""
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
    return clean


def main() -> int:
    target = Path(os.environ.get("E2E_ARTIFACTS") or ROOT / ".solid_logs" / "e2e-artifacts")
    try:
        run()
    finally:
        clean = keep_logs(target)
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
