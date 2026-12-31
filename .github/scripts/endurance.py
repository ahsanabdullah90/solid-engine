"""The app under load for a long time: made-up files that keep changing, backups, searches, a
stop and start, and parts that are ended by force. At the end no file may be missing from the
app's list and nothing may still wait.

    python .github/scripts/endurance.py MINUTES

For a throwaway CI machine only. It writes endurance.csv (one line a minute) next to the logs.
No cloud AI, no uploads, no speech models.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import e2e

ROOT, LOGS, WINDOWS = e2e.ROOT, e2e.LOGS, e2e.WINDOWS
DRAIN_SECONDS = 15 * 60  # after the load stops, everything must be read within this
OLDEST_JOB_SECONDS = 15 * 60
RETURN_SECONDS = 5 * 60  # a part that was ended by force must be back within this
SAMPLE_SECONDS = 60
LONG_RUN_MINUTES = 180  # growth is judged only on a run at least this long
GROWTH = 1.5
PRESENT = ("NEW", "INDEXED", "LINKED", "INBOX", "ARCHIVED", "ERROR")
PAGE = 1000
# Incidents that the things this script does on purpose may leave behind.
EXPECTED_INCIDENTS = {"WATCHER_COOLDOWN"}
# A backup whose part was ended keeps its slot this long (the app frees it after ten minutes).
SLOT_SECONDS = 11 * 60
# made_up_load's own note in its folder: the app lists it like any file, the ledger does not.
LOAD_MARKER = ".made-up-load.json"

ARQ_WAITING = """
import asyncio, json, time
from redis.asyncio import Redis
from app.config import settings

async def main():
    redis = Redis.from_url(settings.redis_url)
    now = time.time() * 1000
    due = [s for _, s in await redis.zrange("arq:queue", 0, -1, withscores=True) if s <= now]
    print(json.dumps({"jobs": len(due), "oldest": (now - min(due)) / 1000 if due else 0}))
    await redis.aclose()

asyncio.run(main())
"""


# The app's own list of one watched folder, read a page at a time by the app's own Python.
ASSETS = """
import asyncio, json, sys, uuid
from sqlalchemy import select
from app.db.models import Asset
from app.db.session import AsyncSessionLocal

async def main(root, size):
    found, after = [], None
    async with AsyncSessionLocal() as db:
        while True:
            query = select(Asset.id, Asset.full_path, Asset.sha256, Asset.status)
            query = query.where(Asset.root_id == root).order_by(Asset.id).limit(size)
            if after is not None:
                query = query.where(Asset.id > after)
            page = (await db.execute(query)).all()
            found += [
                {"id": str(i), "full_path": p, "sha256": s, "status": st.value}
                for i, p, s, st in page
            ]
            if len(page) < size:
                break
            after = page[-1][0]
    print(json.dumps(found))

asyncio.run(main(uuid.UUID(sys.argv[1]), int(sys.argv[2])))
"""


def _key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def differences(want: dict[str, str], listed: list[dict]) -> list[str]:
    """What the app's list says against what must be on disk (path -> SHA-256)."""
    want = {_key(path): digest for path, digest in want.items()}
    present = {
        _key(a["full_path"]): a
        for a in listed
        if a["status"] in PRESENT and Path(a["full_path"]).name != LOAD_MARKER
    }
    wrong = [f"not in the app's list: {path}" for path in sorted(want.keys() - present.keys())]
    wrong += [
        f"listed as present but not there: {path}" for path in sorted(present.keys() - want.keys())
    ]
    for path in sorted(want.keys() & present.keys()):
        if present[path]["sha256"] != want[path]:
            wrong.append(f"the app knows other content: {path}")
        if present[path]["status"] == "ERROR":
            wrong.append(f"could not be read: {path}")
    return wrong


def growth(rows: list[dict], minutes: float) -> tuple[list[str], list[str]]:
    """(what to say, what failed): memory and handles early in the run against its end.

    Only a long run can fail for it: in a short one the app is still warming up.
    """
    said: list[str] = []
    failed: list[str] = []
    if len(rows) < 10:
        return said, [f"only {len(rows)} samples were taken"]
    fifth = max(1, len(rows) // 5)
    early, late = rows[fifth : 2 * fifth], rows[-fifth:]
    keys = dict.fromkeys(k for r in rows for k in r if k.endswith(("_mb", "_handles")))
    for key in keys:
        if key in ("database_mb", "logs_mb"):
            continue
        before = statistics.median(r.get(key, 0) for r in early)
        after = statistics.median(r.get(key, 0) for r in late)
        said.append(f"{key}: {before:.0f} early, {after:.0f} at the end")
        if minutes >= LONG_RUN_MINUTES and before and after > before * GROWTH:
            failed.append(f"{key} grew from {before:.0f} to {after:.0f}")
    return said, failed


def unexpected(incidents: list[dict]) -> list[str]:
    """The incidents that nothing the script does on purpose explains."""
    return [
        f"incident {i['error_code']}: {i['message'][:300]}"
        for i in incidents
        if i["error_code"] not in EXPECTED_INCIDENTS
    ]


def say(text: str) -> None:
    print(f"[endurance {time.strftime('%H:%M:%S')}] {text}", flush=True)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pids() -> dict[str, int]:
    try:
        listed = json.loads((LOGS / "pids.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return {entry["name"]: entry["pid"] for entry in listed}


def processes() -> dict[int, tuple[int, str, int, int]]:
    """Every process of the computer: pid -> (parent, name, bytes of memory, open handles)."""
    found: dict[int, tuple[int, str, int, int]] = {}
    if WINDOWS:
        command = (
            "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,"
            "WorkingSetSize,HandleCount | ConvertTo-Json -Compress"
        )
        done = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        for p in json.loads(done.stdout):
            found[p["ProcessId"]] = (
                p["ParentProcessId"],
                p["Name"],
                int(p["WorkingSetSize"] or 0),
                int(p["HandleCount"] or 0),
            )
        return found
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            status = dict(
                line.split(":", 1) for line in (entry / "status").read_text().splitlines()
            )
            handles = len(os.listdir(entry / "fd"))
        except OSError:
            continue  # ended meanwhile, or not ours
        memory = int(status.get("VmRSS", "0 kB").split()[0]) * 1024
        found[int(entry.name)] = (
            int(status["PPid"]),
            status["Name"].strip(),
            memory,
            handles,
        )
    return found


def usage() -> dict[str, int]:
    """Memory (MB) and handles of each part, counting the processes it started."""
    table = processes()
    children: dict[int, list[int]] = {}
    for pid, (parent, *_) in table.items():
        children.setdefault(parent, []).append(pid)

    def family(top: int) -> set[int]:
        seen: set[int] = set()
        todo = [top]
        while todo:
            pid = todo.pop()
            if pid in table and pid not in seen:
                seen.add(pid)
                todo += children.get(pid, [])
        return seen

    named = {name: family(pid) for name, pid in pids().items() if name != "supervisor"}
    for part, word in (("database", "postgres"), ("redis", "redis")):
        named[part] = {pid for pid, p in table.items() if word in p[1].lower()}
    row: dict[str, int] = {}
    for part, members in named.items():
        row[f"{part}_mb"] = sum(table[pid][2] for pid in members) // (1024 * 1024)
        row[f"{part}_handles"] = sum(table[pid][3] for pid in members)
    return row


def waiting_jobs() -> dict[str, float]:
    done = subprocess.run(
        [e2e.app_python(), "-c", ARQ_WAITING],
        cwd=ROOT / "backend",
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(done.stdout.strip().splitlines()[-1])


def folder_mb(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        try:
            total += path.stat().st_size
        except OSError:
            continue  # the database removes its own files as it goes
    return total // (1024 * 1024)


class Run:
    def __init__(self, minutes: float, out: Path) -> None:
        self.minutes = minutes
        self.out = out
        self.failures: list[str] = []
        self.rows: list[dict] = []
        scratch = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
        base = Path(tempfile.mkdtemp(prefix="solid-load-", dir=scratch))
        self.load_folder = base / "made up files"
        self.moves = base / "moves"
        self.backups = base / "backups"
        self.ledger = base / "ledger.jsonl"
        for folder in (self.load_folder, self.moves / "filed", self.backups):
            folder.mkdir(parents=True)
        self.roots: dict[str, str] = {}
        self.moved: dict[str, str] = {}  # where an approved move put a file -> its fingerprint
        self.number = 0
        self.cut_at: float | None = None  # when a backup's part was ended
        self.app: e2e.App | None = None

    def fail(self, text: str) -> None:
        say(f"FAILED: {text}")
        self.failures.append(text)

    # --- setting up -----------------------------------------------------------------------

    def set_up(self) -> None:
        load = e2e.api("/roots", {"name": "Made-up load", "root_path": str(self.load_folder)})
        moves = e2e.api("/roots", {"name": "Made-up moves", "root_path": str(self.moves)})
        self.roots = {"load": load["id"], "moves": moves["id"]}
        category = e2e.api("/categories", {"name": "Made-up invoices"})
        e2e.api(
            "/rules",
            {
                "name": "Made-up invoices",
                "filename_glob": "invoice*",
                "target_type": "CATEGORY",
                "target_id": category["id"],
                "auto_move_folder": str(self.moves / "filed"),
            },
        )
        patch("/backup/target", {"path": str(self.backups)})

    # --- what goes on during the run ------------------------------------------------------

    def move_one(self) -> None:
        """A file for the rule; approve its move (only ever one inside the moves folder)."""
        self.number += 1
        path = self.moves / f"invoice {self.number}.txt"
        path.write_text(f"Made-up invoice {self.number} for planks.\n", encoding="utf-8")
        fingerprint = sha256(path)
        e2e.api(f"/roots/{self.roots['moves']}/reconcile", {})

        def proposed() -> dict | None:
            e2e.api("/workload/run-now", {})
            ours = {
                a["id"]
                for a in self.assets("moves")
                if Path(a["full_path"]).name == path.name and a["status"] != "MISSING"
            }
            return next((p for p in e2e.api("/proposals") if p["asset_id"] in ours), None)

        proposal = e2e.wait_for("a move to be proposed", proposed, 600)
        e2e.api(f"/proposals/{proposal['id']}/decide", {"approved": True})
        target = self.moves / "filed" / path.name
        e2e.wait_for("the approved move", target.is_file, 120)
        if path.exists() or sha256(target) != fingerprint:
            self.fail(f"the approved move of {path.name} did not arrive as it left")
        self.moved[str(target)] = fingerprint

    def slow_file(self) -> None:
        """A file written over a minute and a half, as a big download is."""
        path = self.moves / "slow report.txt"
        with path.open("w", encoding="utf-8") as out:
            for line in range(90):
                out.write(f"Made-up line {line} of a slow report.\n")
                out.flush()
                time.sleep(1)
        self.moved[str(path)] = sha256(path)

    def search(self) -> None:
        e2e.api("/search", {"query": "made-up invoice planks", "limit": 10})

    def backup(self) -> None:
        def free() -> bool:
            return not e2e.api("/backup/running")["running"]

        if not free():
            left = 60.0
            if self.cut_at is not None:
                left = max(left, self.cut_at + SLOT_SECONDS - time.monotonic())
            say("waiting for the backup slot")
            e2e.wait_for("the backup slot to be free", free, int(left))
        post("/backup/run", {}, timeout=900)
        dumps = [
            s
            for s in e2e.api("/backup/snapshots")
            if s["action_type"] == "BACKUP_SNAPSHOT" and s["sha256"]
        ]
        if not dumps:
            raise SystemExit("A backup left no database copy.")
        newest = max(dumps, key=lambda s: s["created_at"])
        report = post(f"/backup/snapshots/{newest['id']}/restore-test", {}, timeout=900)
        if not report["passed"]:
            self.fail(f"a restore test did not pass: {report['checks']}")

    # --- on purpose: cuts -----------------------------------------------------------------

    def end_by_force(self, part: str) -> None:
        old = pids().get(part)
        if old is None:
            self.fail(f"{part} is not written down, so it could not be ended")
            return
        say(f"ending {part} by force (process {old}, started by the app under test)")
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(old)], check=False)
        else:
            os.kill(old, 9)

        def back() -> bool:
            if pids().get(part) in (None, old):
                return False
            try:
                e2e.api("/health")
            except OSError:
                return False
            return True

        e2e.wait_for(f"{part} to come back", back, RETURN_SECONDS)
        say(f"{part} is back")

    def cut_a_scan(self) -> None:
        for name in self.roots.values():
            e2e.api(f"/roots/{name}/reconcile", {})
        self.end_by_force("arq")

    def cut_a_backup(self) -> None:
        def start() -> None:
            try:
                post("/backup/run", {}, timeout=900)
            except OSError as exc:  # the part that ran it is ended on purpose
                say(f"the backup was cut off ({type(exc).__name__})")

        self.cut_at = time.monotonic()
        thread = threading.Thread(target=start)
        thread.start()
        time.sleep(1)
        running = e2e.api("/backup/running")
        say(f"a backup is running: {running}")
        self.end_by_force("fastapi")
        thread.join(timeout=900)

    def stop_and_start(self) -> None:
        assert self.app is not None
        self.app.stop()
        time.sleep(60)  # the files go on changing while the app is away
        self.app = e2e.App("endurance-again")
        for root in self.roots.values():
            e2e.api(f"/roots/{root}/reconcile", {})

    # --- looking --------------------------------------------------------------------------

    def assets(self, root: str) -> list[dict]:
        done = subprocess.run(
            [e2e.app_python(), "-c", ASSETS, self.roots[root], str(PAGE)],
            cwd=ROOT / "backend",
            capture_output=True,
            text=True,
            check=True,
            timeout=300,
        )
        return json.loads(done.stdout.strip().splitlines()[-1])

    def sample(self, minute: int) -> None:
        row: dict = {"minute": minute}
        row.update(usage())
        row.update(waiting_jobs())
        row["waiting_files"] = e2e.api("/workload")["waiting_to_read"]
        row["database_mb"] = folder_mb(ROOT / ".solid_runtime" / "pgdata")
        row["logs_mb"] = folder_mb(LOGS)
        self.rows.append(row)
        keys = list(dict.fromkeys(k for r in self.rows for k in r))
        with (self.out / "endurance.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, keys, restval="")
            writer.writeheader()
            writer.writerows(self.rows)
        say(" ".join(f"{k}={v}" for k, v in row.items()))
        if row["oldest"] > OLDEST_JOB_SECONDS:
            self.fail(f"a job has waited {row['oldest']:.0f} s")

    def compare(self, book: Path) -> list[str]:
        """What the app's list says against what is on disk, as the ledger and we know it."""
        sys.path.insert(0, str(ROOT))
        from tools.made_up_load import read_ledger

        load = {
            str(self.load_folder / rel): digest for rel, digest in read_ledger(book).state.items()
        }
        return [
            *differences(load, self.assets("load")),
            *differences(self.moved, self.assets("moves")),
        ]

    # --- the run ----------------------------------------------------------------------------

    def step(self, what: str, work) -> None:
        say(what)
        try:
            work()
        except (Exception, SystemExit) as exc:  # one fault must not hide the ones after it
            traceback.print_exc()
            self.fail(f"{what}: {type(exc).__name__}: {exc}")

    def load(self) -> subprocess.Popen:
        command = [sys.executable, "-m", "tools.made_up_load", "run"]
        command += ["--folder", str(self.load_folder), "--ledger", str(self.ledger)]
        command += ["--minutes", str(self.minutes), "--seed", "1"]
        with (self.out / "load.log").open("wb") as log:
            return subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)

    def go(self) -> None:
        self.app = e2e.App("endurance-start")
        load = None
        try:
            self.set_up()
            load = self.load()
            total = self.minutes * 60
            started = time.monotonic()
            # (when, as a share of the run; what) - each done once, in order
            once = [
                (0.10, "a slow file", self.slow_file),
                (0.25, "a scan cut by force", self.cut_a_scan),
                (0.45, "a stop and a start", self.stop_and_start),
                (0.65, "a backup cut by force", self.cut_a_backup),
                (0.80, "a backup and a restore test after the cuts", self.backup),
            ]
            every = {  # seconds between, and when it is next due
                "a search": [self.search, 240, 120.0],
                "a move": [self.move_one, max(300, total / 6), 30.0],
                "a backup and restore test": [self.backup, min(3600, total / 3), 180.0],
            }
            minute = 0
            while (passed := time.monotonic() - started) < total:
                if passed >= minute * SAMPLE_SECONDS:
                    self.step(f"minute {minute}", lambda: self.sample(int(passed // 60)))
                    minute = int(passed // SAMPLE_SECONDS) + 1
                if once and passed >= once[0][0] * total:
                    _, what, work = once.pop(0)
                    self.step(what, work)
                for what, plan in every.items():
                    if time.monotonic() - started >= plan[2]:
                        self.step(what, plan[0])
                        plan[2] = time.monotonic() - started + plan[1]
                time.sleep(5)
            for _, what, _work in once:
                self.fail(f"never reached: {what}")
            self.finish(load)
        finally:
            if load is not None and load.poll() is None:
                load.terminate()  # our own child
            self.step("the last stop", self.app.stop)

    def finish(self, load: subprocess.Popen) -> None:
        code = load.wait(timeout=600)
        say((self.out / "load.log").read_text(encoding="utf-8", errors="replace")[-3000:])
        if code == 1:
            say("the load left some files alone (see above); they are still compared")
        elif code != 0:
            self.fail(f"the load program ended with {code}")
        check = [sys.executable, "-m", "tools.made_up_load", "check"]
        check += ["--folder", str(self.load_folder), "--ledger", str(self.ledger)]
        done = subprocess.run(check, cwd=ROOT, check=False, capture_output=True, text=True)
        say(done.stdout)
        if done.returncode != 0:
            self.fail("the folder on disk is not what the ledger says")

        def quiet() -> bool:
            e2e.api("/workload/run-now", {})
            time.sleep(20)
            return not waiting_jobs()["jobs"] and not e2e.api("/workload")["waiting_to_read"]

        say("the load has stopped; waiting for the app to finish")
        self.step("everything read", lambda: e2e.wait_for("the queue", quiet, DRAIN_SECONDS))
        # What the watcher alone missed is told, then a full scan is asked for, as a person would.
        early = self.compare(self.ledger)
        say(f"before a last scan, differences: {len(early)}")
        for line in early[:20]:
            say(f"  {line}")
        for root in self.roots.values():
            e2e.api(f"/roots/{root}/reconcile", {})
        time.sleep(30)
        self.step("everything read after the scan", lambda: e2e.wait_for("q", quiet, 600))
        wrong = self.compare(self.ledger)
        for line in wrong[:50]:
            say(f"  {line}")
        if wrong:
            self.fail(f"{len(wrong)} differences between the disk and the app's list")
        self.step("a last backup and restore test", self.backup)
        self.judge()

    def judge(self) -> None:
        incidents = e2e.api("/incidents?limit=200&unresolved=false")
        if len(incidents) >= 200:  # the most one answer holds; older ones would go unseen
            self.fail("200 or more incidents, so not all of them could be looked at")
        codes: dict[str, int] = {}
        for incident in incidents:
            codes[incident["error_code"]] = codes.get(incident["error_code"], 0) + 1
        say(f"incidents: {codes or 'none'}")
        for text in unexpected(incidents):
            self.fail(text)
        said, failed = growth(self.rows, self.minutes)
        for text in said:
            say(text)
        for text in failed:
            self.fail(text)


def request(method: str, path: str, data: dict, timeout: int):
    asked = urllib.request.Request(
        f"http://localhost:{e2e.ports()[0]}/api{path}",
        data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Solid-Request": "1"},
        method=method,
    )
    try:
        with urllib.request.urlopen(asked, timeout=timeout) as answer:  # this computer only
            return json.loads(answer.read() or b"null")
    except urllib.error.HTTPError as exc:
        said = exc.read().decode("utf-8", errors="replace")[:500]
        raise SystemExit(f"{method} {path} answered {exc.code}: {said}") from exc


def post(path: str, data: dict, timeout: int = 60):
    return request("POST", path, data, timeout)


def patch(path: str, data: dict, timeout: int = 60):
    return request("PATCH", path, data, timeout)


def main() -> int:
    if not os.environ.get("CI"):
        say("Refused: this is for a throwaway CI machine. It would fill your own app with data.")
        return 2
    minutes = float(sys.argv[1])
    out = Path(os.environ.get("E2E_ARTIFACTS") or ROOT / ".solid_logs" / "e2e-artifacts")
    out.mkdir(parents=True, exist_ok=True)
    run = Run(minutes, out)
    try:
        run.go()
    finally:
        # The logs are only shown in the job's output when something failed, never kept.
        with tempfile.TemporaryDirectory() as logs:
            clean = e2e.keep_logs(Path(logs), show=bool(run.failures))
        passed = not run.failures and clean and len(run.rows) > 0
        summary = [f"minutes: {minutes:g}", f"samples: {len(run.rows)}", *run.failures]
        summary.append("passed" if passed else f"failed ({len(run.failures)} failures)")
        (out / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
    for text in run.failures:
        say(f"FAILED: {text}")
    say(summary[-1])
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
