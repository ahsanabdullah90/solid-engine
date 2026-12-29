"""The job list survives a job that is gone."""

from __future__ import annotations

import asyncio
from typing import Any

from arq.constants import default_queue_name, job_key_prefix, result_key_prefix
from arq.jobs import serialize_job, serialize_result

from app.services import job_queue


class FakeRedis:
    """Only what the job list reads: the queue, the keys and their values."""

    default_queue_name = default_queue_name

    def __init__(self, queue: list[str], values: dict[str, bytes], gone: list[str]) -> None:
        self.queue, self.values, self.gone = queue, values, gone

    async def zrange(self, *_: Any, **__: Any) -> list[tuple[bytes, float]]:
        return [(job_id.encode(), 1.0) for job_id in self.queue]

    async def zscore(self, *_: Any) -> float:
        return 1.0

    async def keys(self, pattern: str) -> list[bytes]:
        prefix = pattern.rstrip("*")
        # ``gone`` are keys that are listed and have expired by the time they are read.
        return [key.encode() for key in [*self.values, *self.gone] if key.startswith(prefix)]

    async def get(self, key: str) -> bytes | None:
        return self.values.get(key)


def queued(function: str) -> bytes:
    return serialize_job(function, ("a",), {}, 1, 1000)


def done(function: str, job_id: str) -> bytes:
    value = serialize_result(function, (), {}, 1, 1000, True, None, 2000, 3000, "r", "q", job_id)
    assert value is not None
    return value


def test_a_job_that_is_gone_is_left_out_and_the_rest_is_listed() -> None:
    pool = FakeRedis(
        queue=["expired", "waiting"],
        values={
            job_key_prefix + "waiting": queued("ocr"),
            result_key_prefix + "finished": done("ocr", "finished"),
            result_key_prefix + "other": done("backup", "other"),
        },
        gone=[result_key_prefix + "just-expired", "arq:in-progress:just-finished"],
    )

    waiting, running, finished = asyncio.run(job_queue.snapshot(pool, {"ocr"}))  # type: ignore[arg-type]

    assert [(job.job_id, job.function) for job in waiting] == [("waiting", "ocr")]
    assert running == []
    assert [result.job_id for result in finished] == ["finished"]
