"""The backend tests in several parts side by side.

    python scripts/test_parts.py --parts 4 [--cov]

Whole test files are shared out when the run starts, so a new file always lands in a part. Each part
has its own temporary folder and coverage file and, with RUN_DB_TESTS=1, its own database (made
beside the one in DATABASE_URL, on the same server) and Redis number. The run fails if a part fails
or the parts together ran fewer cases than the whole set. With --cov the parts' coverage is joined
before the floor in pyproject.toml is checked.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

BACKEND_DIR = Path(__file__).resolve().parents[1]
PART_SECONDS = 25 * 60  # a part that hangs is ended, so that what it printed is still shown

# Seconds of the slowest files (Linux, database on, 2026-12-31). Only the balance between the parts
# depends on them: a file not listed here counts by its number of tests.
SLOW_FILES = {
    "test_backup_alerts.py": 68,
    "test_waiting_files.py": 58,
    "test_api_contract.py": 40,
    "test_addon_env.py": 37,
    "test_startup_defaults.py": 30,
    "test_go_back.py": 27,
    "test_module_switch.py": 27,
    "test_vault_cloud_journal.py": 26,
    "test_new_computer_steps.py": 26,
    "test_new_pc.py": 26,
    "test_late_sorts.py": 24,
    "test_api_routes.py": 22,
    "test_supervisor_run.py": 20,
    "test_move_journal.py": 20,
}
SECONDS_PER_TEST = 0.4


def _seconds(file: Path) -> float:
    tests = len(re.findall(r"^\s*(?:async )?def test_", file.read_text(encoding="utf-8"), re.M))
    return SLOW_FILES.get(file.name, tests * SECONDS_PER_TEST)


def split(files: list[Path], parts: int) -> list[list[Path]]:
    """Every file in exactly one part, the slow ones spread out first."""
    lists: list[list[Path]] = [[] for _ in range(parts)]
    totals = [0.0] * parts
    weights = {file: _seconds(file) for file in files}
    for file in sorted(files, key=lambda f: (-weights[f], f.name)):
        lightest = totals.index(min(totals))
        lists[lightest].append(file)
        totals[lightest] += weights[file]
    return [sorted(one) for one in lists]


def part_env(base: dict[str, str], number: int, folder: Path) -> dict[str, str]:
    """What part `number` runs with: nothing it writes is shared with another part."""
    env = dict(base)
    env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(folder)
    env["COVERAGE_FILE"] = str(folder.parent / f"coverage.{number}")
    if base.get("RUN_DB_TESTS") == "1":
        database = urlsplit(base["DATABASE_URL"])
        env["DATABASE_URL"] = urlunsplit(database._replace(path=f"{database.path}_{number}"))
        redis = urlsplit(base.get("REDIS_URL", "redis://localhost:6379/0"))
        env["REDIS_URL"] = urlunsplit(redis._replace(path=f"/{number}"))
    return env


async def _make_databases(urls: list[str], beside: str) -> None:
    # As the database tests do: never on a server the app's own database is on.
    if "test" not in urlsplit(beside).path.lower():
        raise SystemExit("RUN_DB_TESTS=1 needs a DATABASE_URL whose database name contains 'test'.")
    import asyncpg

    connection = await asyncpg.connect(beside.replace("+asyncpg", ""))
    try:
        for url in urls:
            name = urlsplit(url).path.lstrip("/")
            if not await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
                await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


def _collected(env: dict[str, str]) -> int:
    said = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    ids = [line for line in said.stdout.splitlines() if line.startswith("tests/") and "::" in line]
    if said.returncode != 0 or not ids:
        print(said.stdout[-4000:], said.stderr[-4000:], sep="\n")
        raise SystemExit("The tests could not be listed.")
    return len(ids)


def _cases(report: Path) -> int:
    """How many cases a part ran, skipped ones included. No report: none."""
    if not report.is_file():
        return 0
    suites = ET.parse(report).iter("testsuite")  # noqa: S314 (the report pytest just wrote)
    return sum(int(suite.get("tests", "0")) for suite in suites)


def run(parts: int, cov: bool = False) -> int:
    base = dict(os.environ)
    files = sorted((BACKEND_DIR / "tests").rglob("test_*.py"))
    lists = [[f.relative_to(BACKEND_DIR) for f in one] for one in split(files, parts)]
    # A short name: tests make long paths below it. Not mkdtemp: on Windows its owner-only folder
    # shuts out initdb, which gives up the administrator's rights before it writes.
    root = Path(tempfile.gettempdir()) / f"sp-{uuid.uuid4().hex[:8]}"
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    started = time.monotonic()
    try:
        envs = []
        for number in range(1, parts + 1):
            folder = root / str(number)
            folder.mkdir()
            envs.append(part_env(base, number, folder))
        if base.get("RUN_DB_TESTS") == "1":
            urls = [env["DATABASE_URL"] for env in envs]
            asyncio.run(_make_databases(urls, base["DATABASE_URL"]))
        whole = _collected(base)

        running = []
        for number, (env, names) in enumerate(zip(envs, lists, strict=True), start=1):
            if not names:  # pytest without names would run everything
                continue
            log = (root / f"part{number}.log").open("w+b")
            command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
            command += [f"--junitxml={root / f'part{number}.xml'}"]
            if cov:
                command += ["--cov", "--cov-report=", "--cov-fail-under=0"]
            command += [name.as_posix() for name in names]
            process = subprocess.Popen(
                command, cwd=BACKEND_DIR, env=env, stdout=log, stderr=subprocess.STDOUT
            )
            running.append((number, process, log))

        failed: list[int] = []
        ran = 0
        for number, process, log in running:
            try:
                code = process.wait(max(1, started + PART_SECONDS - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                code = process.wait()
                print(f"Part {number} did not finish in {PART_SECONDS // 60} minutes.")
            log.seek(0)
            cases = _cases(root / f"part{number}.xml")
            ran += cases
            print(f"\n===== part {number} of {parts}: {cases} cases, exit code {code} =====")
            sys.stdout.flush()
            sys.stdout.buffer.write(log.read())
            sys.stdout.flush()
            log.close()
            if code != 0:
                failed.append(number)

        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        print(f"\n{ran} of {whole} cases ran in {parts} parts, {minutes} min {seconds} s.")
        if failed:
            print(f"Failed: part {', '.join(map(str, failed))}.")
            return 1
        if ran < whole:
            print("Fewer cases ran than the whole set holds.")
            return 1
        if not cov:
            return 0
        coverage = [sys.executable, "-m", "coverage"]
        data = [env["COVERAGE_FILE"] for env in envs if Path(env["COVERAGE_FILE"]).is_file()]
        joined = subprocess.run([*coverage, "combine", *data], cwd=BACKEND_DIR, check=False)
        if joined.returncode != 0:
            return joined.returncode
        sys.stdout.flush()
        return subprocess.run([*coverage, "report"], cwd=BACKEND_DIR, check=False).returncode
    finally:
        shutil.rmtree(root, ignore_errors=True)  # this run's own folder, nothing of the person's


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--parts", type=int, default=4)
    parser.add_argument("--cov", action="store_true")
    asked = parser.parse_args()
    return run(max(1, asked.parts), asked.cov)


if __name__ == "__main__":
    raise SystemExit(main())
