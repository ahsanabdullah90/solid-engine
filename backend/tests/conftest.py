from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.config import settings
from app.module_registry import fill_links
from app.modules.cloud_storage import cloud_reconciliation
from app.services import (
    activity,
    cloud_door,
    cloud_trust,
    embeddings,
    extractors,
    incidents,
    job_queue,
    long_run,
    read_result,
    sent_log,
)
from app.services.readers import scan
from app.services.readers.items import Limits
from app.services.readers.process import read_whole

# As the API and the worker do when they start: parts that may not import each other are linked.
fill_links()


@pytest.fixture(autouse=True)
def no_activity_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that runs a route or a job writes no activity entry: a connection it opened would
    stay in the pool of a closed event loop. `test_activity.py` switches it back on."""
    monkeypatch.setattr(activity, "_writes", lambda: False)


@pytest.fixture(autouse=True)
def _not_closing() -> None:
    """A test that closes a part leaves "the app is closing" set, and the next tool is ended."""
    long_run._closing.clear()


@pytest.fixture(autouse=True)
def nothing_in_the_queue(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """What is waiting in the job queue, without Redis. A test adds the ids it wants there."""
    queued: set[str] = set()

    async def waiting(pool: object, function: str) -> set[str]:
        return queued

    monkeypatch.setattr(job_queue, "waiting_arguments", waiting)
    return queued


@pytest.fixture(autouse=True)
def _no_page_reader_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests do not depend on a text reader this computer may have. `test_page_ocr.py` adds one."""
    monkeypatch.setattr(scan, "engine", lambda: None)


@pytest.fixture
def no_sent_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The record of what left this PC, without a database."""

    async def start(**_k: object) -> uuid.UUID:
        return uuid.uuid4()

    async def finish(*_a: object, **_k: object) -> None:
        return None

    async def may_go(*_a: object, **_k: object) -> bool:
        return False  # the files are made up; `test_private_inside_open.py` tests the real look

    monkeypatch.setattr(sent_log, "start", start)
    monkeypatch.setattr(sent_log, "finish", finish)
    monkeypatch.setattr(cloud_door, "any_must_stay", may_go)


@pytest.fixture
def free_to_spend(monkeypatch: pytest.MonkeyPatch, no_sent_log: None) -> None:
    """The cloud door's spending record, without a database: every call fits under the limit."""

    async def reserve(*_a: object, **_k: object) -> uuid.UUID:
        return uuid.uuid4()

    async def settle(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(cloud_door, "reserve_cloud_call", reserve)
    monkeypatch.setattr(cloud_door, "settle_cloud_call", settle)


@pytest.fixture(autouse=True)
def _no_reader_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """A job under test reads here, with no child process. `test_read_result.py` uses one."""
    monkeypatch.setattr(
        extractors.pdf_process,
        "read",
        lambda path, limits=None: extractors._fast_pdf_job(path, limits or Limits()),
    )
    monkeypatch.setattr(
        read_result.reader_process,
        "read",
        lambda path, limits=None: read_whole(path, limits or Limits()),
    )


@pytest.fixture(autouse=True)
def _isolate_upload_copies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy an upload is made from goes in the test's folder, not in the live cache."""
    monkeypatch.setattr(cloud_reconciliation, "UPLOAD_DIR", tmp_path / "uploading")


@pytest.fixture(autouse=True)
def _isolate_crash_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pytest incident writes out of the live .solid_cache/logs/crash_report.jsonl."""
    monkeypatch.setattr(incidents, "DEFAULT_CRASH_LOG_PATH", tmp_path / "crash_report.jsonl")


@pytest.fixture(autouse=True)
def _no_search_model_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests do not depend on a search model this computer may have downloaded."""
    monkeypatch.setattr(embeddings, "_choose", lambda: None)
    monkeypatch.setattr(embeddings, "_active", {})


@pytest.fixture(autouse=True)
def _workload_defaults_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test folders live under the system temp folder (AppData on Windows) and must be read.

    The guard would wait for an idle PC, and the starting approval mode is manual: tests that
    check those behaviours switch them back on themselves.
    """
    monkeypatch.setattr(settings, "protect_system_folders", False)
    monkeypatch.setattr(settings, "workload_guard_enabled", False)
    monkeypatch.setattr(settings, "approval_mode", "auto")


class _AnyCloud(dict[str, str]):
    def get(self, name: object, default: object = None) -> str:
        return "drive"


@pytest.fixture(autouse=True)
def _made_up_clouds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests name clouds that no rclone has. `test_real_cloud_only.py` says what each one is."""
    monkeypatch.setattr(cloud_trust, "remote_kinds", _AnyCloud)
