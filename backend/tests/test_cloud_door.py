"""The cloud door: nothing is sent unless the privacy gate said it may, and every send is counted."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.services import cloud_door, sent_log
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
        self.records: list[tuple[str, str]] = []
        self.room = True
        self.fail = False

        async def may_go(*_a: object, **_k: object) -> bool:
            return False  # no record behind the name; test_private_inside_open.py tests it

        monkeypatch.setattr(cloud_door, "any_must_stay", may_go)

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

        async def start(*, purpose: str, **_k: Any) -> uuid.UUID:
            self.records.append((purpose, "started"))
            return uuid.uuid4()

        async def finish(_record: Any, outcome: str, **_k: Any) -> None:
            self.records.append(("", outcome))

        monkeypatch.setattr(sent_log, "start", start)
        monkeypatch.setattr(sent_log, "finish", finish)
        library = SimpleNamespace(messages=SimpleNamespace(create=create))
        monkeypatch.setattr(cloud_door, "AsyncAnthropic", lambda **_: library)
        monkeypatch.setattr(cloud_door, "reserve_cloud_call", reserve)
        monkeypatch.setattr(cloud_door, "settle_cloud_call", settle)


@pytest.fixture
def door(monkeypatch: pytest.MonkeyPatch) -> _Door:
    return _Door(monkeypatch)


def _request(content: Any) -> dict[str, Any]:
    return {**REQUEST, "messages": [{"role": "user", "content": content}]}


async def _send(answer: Any = MAY_LEAVE, request: dict[str, Any] = REQUEST) -> Any:
    return await cloud_door.send(
        "claude",
        answer=answer,
        purpose="sorting",
        files=["a.txt"],
        about=[uuid.uuid4()],
        request=request,
    )


@pytest.mark.parametrize(
    "answer", [None, GateAnswer(private=True), GateAnswer(private=None), False, "no"]
)
async def test_without_the_gates_yes_nothing_is_sent(door: _Door, answer: Any) -> None:
    with pytest.raises(CloudRefused):
        await _send(answer)
    assert door.sent == [] and door.reserved == []


PRIVATE_CONTENT = {
    "plain text": "my passport number",
    "one value of a payload": json.dumps({"filename": "a.txt", "preview": "my passport"}),
    "only in the first pass's summary": json.dumps(
        {"filename": "a.txt", "first_pass_classification": {"summary": "A passport scan."}}
    ),
    "an Urdu word inside JSON": json.dumps(
        {"preview": "\u067e\u0627\u0633\u067e\u0648\u0631\u0679"}
    ),
    "a number across two lines": json.dumps({"preview": "identity card\n3520112345671"}),
    "a text block": [{"type": "text", "text": "my passport number"}],
    "a kind of block the door does not know": [{"type": "document", "source": {}}],
}


@pytest.mark.parametrize("content", PRIVATE_CONTENT.values(), ids=PRIVATE_CONTENT)
async def test_what_reads_private_is_not_sent_whatever_the_answer(
    door: _Door, content: Any
) -> None:
    with pytest.raises(CloudRefused):
        await _send(request=_request(content))
    assert door.sent == [] and door.reserved == [] and door.records == []


async def test_ids_and_our_own_prompt_are_not_read(door: _Door) -> None:
    request = _request(json.dumps({"candidates": [{"target_id": "passport", "name": "Roof"}]}))
    await _send(request={**request, "system": "Never repeat a passport number."})
    assert len(door.sent) == 1


async def test_a_picture_goes_only_if_the_gate_says_it_was_checked(door: _Door) -> None:
    request = _request([{"type": "image", "source": {}}, {"type": "text", "text": "a photo"}])
    with pytest.raises(CloudRefused):
        await _send(request=request)
    assert door.sent == [] and door.reserved == []
    await _send(GateAnswer(private=False, picture_checked=True), request)
    assert len(door.sent) == 1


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


def test_neither_library_sends_again_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cloud_door.settings, "deepseek_api_key", "k")
    assert cloud_door._claude_client().max_retries == 0
    assert cloud_door._deepseek_client().max_retries == 0


async def test_deepseek_is_reached_only_over_https(monkeypatch: pytest.MonkeyPatch) -> None:
    door = _Door(monkeypatch)
    monkeypatch.setattr(cloud_door.settings, "deepseek_base_url", "http://api.deepseek.com/v1")

    with pytest.raises(CloudRefused, match="https"):
        await cloud_door.send(
            "deepseek", answer=MAY_LEAVE, purpose="sorting", files=[], about=[], request=REQUEST
        )

    assert door.reserved == [] and door.records == []


def test_the_estimate_counts_bytes_so_urdu_is_not_undercounted() -> None:
    urdu = "\u0633\u0644\u0627\u0645" * 10
    request = {"system": "", "messages": [{"role": "user", "content": urdu}]}
    assert cloud_door._input_bytes(request) == 2 * len(urdu)
