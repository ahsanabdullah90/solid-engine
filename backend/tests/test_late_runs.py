"""Timed runs missed while the computer slept or the app was closed fold into one."""

from __future__ import annotations

import time

import pytest

from app.services import activity
from app.workers import arq_worker


@pytest.fixture(autouse=True)
def _no_earlier_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arq_worker, "_last_timed_start", {})


def _run(minute_ms: float) -> dict:
    return {"job_id": f"cron:transcribe_waiting_files_job:{int(minute_ms)}"}


async def test_an_hour_of_missed_runs_is_one_run() -> None:
    made: list[str] = []

    async def transcribe_waiting_files_job(ctx: dict) -> dict:
        made.append(ctx["job_id"])
        return {"status": "ok"}

    run = activity.recorded(
        transcribe_waiting_files_job, timed=True, covered=arq_worker._already_covered
    )
    now = time.time() * 1000
    missed = [_run(now - minutes * 60_000) for minutes in range(60, 0, -5)]

    for ctx in missed:
        await run(ctx)

    assert made == [missed[0]["job_id"]]
    await run(_run(time.time() * 1000 + 1000))  # the next minute runs as usual
    assert len(made) == 2


async def test_a_run_that_only_waited_its_turn_is_made() -> None:
    now = time.time() * 1000
    assert not arq_worker._already_covered(_run(now - 3_600_000))
    arq_worker._last_timed_start["transcribe_waiting_files_job"] = now - 1_800_000
    assert not arq_worker._already_covered(_run(now - 60_000))  # due after the last start


def test_a_job_asked_for_by_hand_is_always_made() -> None:
    arq_worker._last_timed_start["read_new_files_job"] = time.time() * 1000 * 2
    assert not arq_worker._already_covered({"job_id": "4f1c2a9be0d44f0d9a1c"})
    assert not arq_worker._already_covered({})


def test_only_the_runs_of_every_few_minutes_fold() -> None:
    for job in arq_worker.WorkerSettings.cron_jobs:
        assert job.coroutine.folds_missed_runs == (job.hour is None), job.name
        assert job.name == f"cron:{job.coroutine.__name__}"
