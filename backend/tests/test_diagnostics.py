"""The diagnostics file holds only what its list names: never a name, a path or a key."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import Asset, AssetStatus, Base, Category, Project, WatchedRoot
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.module_registry import MODULES
from app.services import diagnostics

_DB_NAME = make_url(settings.database_url).database or ""
requires_db = pytest.mark.skipif(
    not (os.getenv("RUN_DB_TESTS", "0") == "1" and "test" in _DB_NAME.lower()),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)


@pytest.fixture
async def empty_database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


# Made up, to be looked for in the file.
PLANTED = (
    "Zarqavia",  # a name
    "Confidential Merger",  # a folder
    "salaries-zarqavia",  # a file
    "42101-1234567-1",  # a CNIC
    "sk-ant-zzzzzzzzzzzzzzzzzzzzzzzz",  # a key
    "ZarqaviaSecretError",  # a made-up error type
    "ZARQAVIA_CODE",  # a made-up incident code
)

LOG = """\
2026-01-02 10:00:00,000 INFO api [-] app.services.diagnostics: Zarqavia opened salaries-zarqavia
2026-01-02 10:00:01,000 ERROR worker [r1] app.services.hashing: could not read Confidential Merger/salaries-zarqavia.pdf
  File "C:\\Zarqavia\\backend\\app\\services\\hashing.py", line 12, in f
  File "/home/Zarqavia/app/salaries-zarqavia.py", line 3, in f
  File "/opt/x/backend/app/Zarqavia.py", line 4, in f
    key = "sk-ant-zzzzzzzzzzzzzzzzzzzzzzzz"  # 42101-1234567-1
ZarqaviaSecretError: 42101-1234567-1
ValueError: Zarqavia
2026-01-02 10:00:02,000 WARNING Zarqavia [r2] Zarqavia.Confidential: Confidential Merger
2026-01-02 10:00:03,000 WARNING api [r3] solid_engine.ZarqaviaSecretError: sk-ant-zzzzzzzzzzzzzzzzzzzzzzzz
"""


def _clean(text: str) -> None:
    for planted in PLANTED:
        assert planted.casefold() not in text.casefold(), planted


def test_the_log_lines_keep_only_where_and_what(tmp_path) -> None:
    (tmp_path / "arq.log").write_text(LOG, encoding="utf-8")
    lines = diagnostics.log_lines_of(tmp_path)
    _clean("\n".join(lines))
    assert lines[0] == (
        "2026-01-02 10:00:01 | ERROR | worker | app.services.hashing | "
        "other error, ValueError | app/services/hashing.py:12"
    )
    # A part the app does not have makes it no line of the app's: nothing of it is taken.
    assert lines[1:] == ["2026-01-02 10:00:03 | WARNING | api | solid_engine"]


def test_a_crash_python_printed_itself_is_kept_without_its_words() -> None:
    crash = (
        "Traceback (most recent call last):\n"
        '  File "/x/app/main.py", line 7, in <module>\n'
        "    open('Zarqavia')\n"
        "builtins.FileNotFoundError: Zarqavia\n"
    )
    [entry] = diagnostics.read_entries(crash.splitlines(), diagnostics.error_names(), "supervisor")
    assert entry.line() == ("time unknown | ERROR | supervisor | FileNotFoundError | app/main.py:7")


@requires_db
async def test_nothing_planted_is_in_the_file(empty_database, tmp_path, monkeypatch) -> None:
    (tmp_path / "fastapi.log").write_text(LOG, encoding="utf-8")
    real = diagnostics.log_lines_of
    monkeypatch.setattr(diagnostics, "log_lines_of", lambda: real(tmp_path))
    async with AsyncSessionLocal() as db_session:
        mark = uuid.uuid4().hex
        root = WatchedRoot(name="Zarqavia", root_path=f"/Confidential Merger/{mark}")
        db_session.add(root)
        await db_session.flush()
        db_session.add_all(
            [
                Asset(
                    root_id=root.id,
                    full_path=f"/Confidential Merger/{mark}/salaries-zarqavia.zarqavia",
                    filename="salaries-zarqavia.zarqavia",
                    ext=".zarqavia",
                    status=AssetStatus.INDEXED,
                ),
                Category(name=f"Zarqavia {mark}"),
                Project(name="Confidential Merger", slug=f"zarqavia-{mark}"),
                SystemIncident(
                    service="Zarqavia",
                    severity=IncidentSeverity.ERROR,
                    error_code="ZARQAVIA_CODE",
                    message="salaries-zarqavia 42101-1234567-1",
                    traceback=LOG,
                    context={"Zarqavia": "sk-ant-zzzzzzzzzzzzzzzzzzzzzzzz"},
                ),
            ]
        )
        await db_session.commit()
        said = await diagnostics.diagnostics_text(db_session, tuple(m.key for m in MODULES))
        _clean(said)
        assert "Files of type: other, 1" in said
        assert "other code" in said and "app/services/hashing.py:12" in said
        assert "Feature: backups on" in said
        # A part that fails says so: Redis may be the only one missing here.
        assert said.count("could not be read") <= 1, said


def test_the_newest_crashes_without_a_time_are_kept(tmp_path) -> None:
    crash = 'Traceback (most recent call last):\n  File "/x/app/main.py", line {n}, in f\n'
    timed = "2026-01-02 10:00:00,000 ERROR api [-] app.main: x\n"
    (tmp_path / "fastapi.log").write_text(
        timed * 250
        + "".join(
            "plain\n2026-01-02 09:00:00,000 INFO api [-] app.main: x\n" + crash.format(n=n)
            for n in range(30)
        ),
        encoding="utf-8",
    )
    lines = diagnostics.log_lines_of(tmp_path)
    crashes = [line for line in lines if line.startswith("time unknown")]
    assert len(crashes) == 20 and crashes[-1].endswith("app/main.py:29")
    assert len(lines) == 220


# Every label of the file, but for the two lists of errors. A new field is added here on purpose.
LABELS = {
    "Versions": ["App", "Database step", "PostgreSQL", "System", "Python", "Installed app"],
    "This computer": ["Memory", "Free on the drive of the app's data", "Graphics card"],
    "Parts": ["api", "worker", "watcher"],
    "Features and cloud AI": [
        "Feature",
        "Cloud AI key anthropic set",
        "Cloud AI key deepseek set",
        "Cloud AI spend today",
        "Cloud AI daily limit",
    ],
    "Counts": [
        "Watched folders",
        "Private",
        "Open",
        "Paused",
        *(f"Files {state.value}" for state in AssetStatus),
        "Files of type",
    ],
    "Jobs": ["Waiting jobs"],
    "Backups": ["Last backup", "Last restore test", "Last test of a database copy"],
}


def _labels(said: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for block in said.split("\n\n")[1:]:
        title, *lines = block.strip("\n").split("\n")
        found[title] = list(dict.fromkeys(line.strip().split(":")[0] for line in lines))
    return found


@requires_db
async def test_the_file_holds_the_listed_fields_and_no_other(empty_database) -> None:
    async with AsyncSessionLocal() as db_session:
        root = WatchedRoot(name="a", root_path=f"/a/{uuid.uuid4().hex}")
        db_session.add(root)
        await db_session.flush()
        db_session.add(
            Asset(
                root_id=root.id, full_path=f"{root.root_path}/a.txt", filename="a.txt", ext=".txt"
            )
        )
        await db_session.commit()
        said = await diagnostics.diagnostics_text(db_session, tuple(m.key for m in MODULES))
    found = _labels(said)
    assert found.pop("Incidents (newest first)") == ["none"]
    found.pop("Warnings and errors in the logs")
    assert found == LABELS, said


def test_the_file_holds_the_listed_parts_and_no_other() -> None:
    assert [title for title, _ in diagnostics.SECTIONS] == [
        "Versions",
        "This computer",
        "Parts",
        "Features and cloud AI",
        "Counts",
        "Jobs",
        "Backups",
        "Incidents (newest first)",
        "Warnings and errors in the logs",
    ]


def test_the_command_writes_the_same_file_with_the_database_down(tmp_path) -> None:
    """An app that does not start: no database, no Redis. Run as the owner would run it."""
    (tmp_path / ".solid_logs").mkdir()
    (tmp_path / ".solid_logs" / "fastapi.log").write_text(LOG, encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts" / "diagnostics.py"
    nowhere = "postgresql+asyncpg://nobody:zarqavia@127.0.0.1:1/none"
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy, sys; from pathlib import Path; import app.paths as p; "
            "p.LOG_DIR = Path(sys.argv[1]); "
            "runpy.run_path(sys.argv[2], run_name='__main__')",
            str(tmp_path / ".solid_logs"),
            str(script),
        ],
        cwd=script.parents[1],
        check=False,
        env={**os.environ, "DATABASE_URL": nowhere, "REDIS_URL": "redis://127.0.0.1:1"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    [file] = (tmp_path / ".solid_logs").glob("solid-engine-diagnostics-*.txt")
    said = file.read_text(encoding="utf-8")
    _clean(said)
    assert "could not be read" in said and "app/services/hashing.py:12" in said


@pytest.mark.parametrize(
    ("broken", "said"),
    [
        ("raise ModuleNotFoundError('gone', name='asyncpg_part')", "asyncpg_part"),
        ("def (", "SyntaxError"),
    ],
)
def test_a_library_that_cannot_be_loaded_says_how_to_repair(
    tmp_path, broken: str, said: str
) -> None:
    (tmp_path / "sqlalchemy.py").write_text(broken, encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts" / "diagnostics.py"
    done = subprocess.run(
        [sys.executable, str(script)],
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 1
    assert said in done.stdout and "Start SolidEngine.bat" in done.stdout
