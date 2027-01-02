"""The Windows checks that need more than the ordinary job has: real drives and a database.

Run by hand on a throw-away Windows runner, never on a person's computer: it makes, fills and
detaches virtual disks, and empties the test database. The database files are already in place
(see ci.yml). Everything in it is made up.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend"

# The tests that have only ever run on Linux, as they need a database, and move or restore files.
DATABASE_TESTS = [
    "test_move_journal",
    "test_cut_leftovers",
    "test_move_api",
    "test_move_sets",
    "test_move_set_undo",
    "test_exact_undo",
    "test_going_and_moving",
    "test_quarantine_date",
    "test_purge_safety",
    "test_folder_removal",
    "test_private_leaving",
]


def diskpart(*lines: str) -> None:
    subprocess.run(["diskpart"], input="\n".join([*lines, "exit"]), check=True, text=True)


def virtual_drive(work: Path, name: str, megabytes: int) -> tuple[Path, str]:
    """A new NTFS drive of its own in a file, and the letter it got."""
    disk = work / f"{name}.vhdx"
    letter = next(x for x in "TUVWXYZRSQP" if not os.path.exists(f"{x}:\\"))
    diskpart(
        f'create vdisk file="{disk}" maximum={megabytes} type=expandable',
        f'select vdisk file="{disk}"',
        "attach vdisk",
        "create partition primary",
        f"format fs=ntfs quick label={name}",
        f"assign letter={letter}",
    )
    return disk, f"{letter}:\\"


def main() -> int:
    if os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true":
        print("This runs on a GitHub Windows runner only.")
        return 2
    # Not mkdtemp: on Windows it shuts everyone else out, and PostgreSQL runs with fewer rights.
    work = Path(os.environ["RUNNER_TEMP"]) / f"solid-windows-checks-{uuid.uuid4().hex[:8]}"
    work.mkdir()
    env = {
        **os.environ,
        "DATA_DIR": str(work / "data"),
        "DATABASE_URL": "postgresql+asyncpg://solid_user:solid_password@localhost:5455/solid_engine_test",
        "REDIS_URL": "redis://localhost:6399/0",
        "RUN_DB_TESTS": "1",
        "ENABLE_LOCAL_GPU": "false",
    }
    (work / "data").mkdir()  # the app never makes a DATA_DIR that is not there
    second = virtual_drive(work, "second", 512)
    small = virtual_drive(work, "small", 64)
    stick = virtual_drive(work, "stick", 128)
    env["SOLID_SECOND_DRIVE"] = second[1]
    env["SOLID_SMALL_DRIVE"] = small[1]
    env["SOLID_UNPLUG_VHD"], env["SOLID_UNPLUG_DRIVE"] = str(stick[0]), stick[1]

    def run(*cmd: str) -> int:
        print(f"> {' '.join(cmd)}", flush=True)
        return subprocess.run([sys.executable, *cmd], check=False, cwd=BACKEND, env=env).returncode

    failed = []
    try:
        for _, drive in (second, small, stick):
            if not os.path.isdir(drive):
                print(f"The virtual drive {drive} is not there.")
                return 1
        if run("scripts/local_services.py", "start"):
            return 1
        try:
            if run("-m", "alembic", "upgrade", "head"):
                return 1
            for name in ["test_windows_checks", *DATABASE_TESTS]:  # one at a time: one database
                # A test that hangs prints where every thread stands, and the job's limit ends it.
                if run(
                    "-m", "pytest", "-q", "-rsP", "-o", "faulthandler_timeout=90", f"tests/{name}.py"
                ):
                    failed.append(name)
        finally:
            run("scripts/local_services.py", "stop")
    finally:
        for disk, _ in (second, small, stick):
            diskpart(f'select vdisk file="{disk}"', "detach vdisk")
    print("FAILED: " + ", ".join(failed) if failed else "All Windows checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
