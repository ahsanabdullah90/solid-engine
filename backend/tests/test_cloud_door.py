"""The cloud door: nothing is sent unless the privacy gate said it may, and every send is counted."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.services import cloud_door
from app.services.cloud_door import CloudRefused, OverDailyLimit
from app.services.privacy import GateAnswer

MAY_LEAVE = GateAnswer(private=False)
REQUEST: dict[str, Any] = {
    "model": "claude-haiku-5-5",
    "max_tokens": 10,
    "system": "Answer briefly.",
    "messages": [{"role": "user", "content": "a timber quote"}],
}


class _Door:
    """The library and the spending record, standing in."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sent: list[dict[str, Any]] = []
        self.reserved: list[float] = []
        self.settled: list[dict[str, Any]] = []
        self.room = True
        self.fail = False

        async def create(**request: Any) -> Any:
            self.sent.append(request)
            if self.fail:
                raise TimeoutError("no answer")
            return SimpleNamespace(usage=SimpleNamespace(input_tokens=11, output_tokens=7))

        async def reserve(_db: Any, *, estimated_usd: float, **_k: Any) -> uuid.UUID | None:
            self.reserved.append(estimated_usd)
            return uuid.uuid4() if self.room else None

        async def settle(_db: Any, _reservation: Any, **kwargs: Any) -> None:
            self.settled.append(kwargs)

        library = SimpleNamespace(messages=SimpleNamespace(create=create))
        monkeypatch.setattr(cloud_door, "AsyncAnthropic", lambda **_: library)
        monkeypatch.setattr(cloud_door, "reserve_cloud_call", reserve)
        monkeypatch.setattr(cloud_door, "settle_cloud_call", settle)


@pytest.fixture
def door(monkeypatch: pytest.MonkeyPatch) -> _Door:
    return _Door(monkeypatch)


async def _send(answer: Any = MAY_LEAVE, texts: tuple[str, ...] = ("a timber quote",)) -> Any:
    return await cloud_door.send("claude", answer=answer, texts=texts, request=REQUEST)


@pytest.mark.parametrize(
    "answer", [None, GateAnswer(private=True), GateAnswer(private=None), False, "no"]
)
async def test_without_the_gates_yes_nothing_is_sent(door: _Door, answer: Any) -> None:
    with pytest.raises(CloudRefused):
        await _send(answer)
    assert door.sent == [] and door.reserved == []


async def test_text_that_reads_private_is_not_sent_whatever_the_answer(door: _Door) -> None:
    with pytest.raises(CloudRefused):
        await _send(texts=("quote.pdf", "my passport number"))
    assert door.sent == []


async def test_a_send_past_the_daily_limit_is_not_made(door: _Door) -> None:
    door.room = False
    with pytest.raises(OverDailyLimit):
        await _send()
    assert door.sent == [] and door.settled == []


async def test_a_send_is_reserved_then_settled_with_what_it_used(door: _Door) -> None:
    await _send()
    assert door.sent == [REQUEST] and door.reserved[0] > 0
    [settled] = door.settled
    assert (settled["input_tokens"], settled["output_tokens"]) == (11, 7)


async def test_a_failed_send_keeps_its_estimate(door: _Door) -> None:
    door.fail = True
    with pytest.raises(TimeoutError):
        await _send()
    [settled] = door.settled
    assert settled["failed"] is True
