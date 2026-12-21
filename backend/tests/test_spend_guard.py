"""Spend guard: a call reserves its estimate first, so parallel calls cannot pass the cap together."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.services import cost_guard


class FakeDB:
    def __init__(self, spent: float) -> None:
        self.spent = spent
        self.added: list[Any] = []
        self.rows: dict[uuid.UUID, Any] = {}
        self.commits = 0
        self.rolled_back = False
        self.locked = False

    async def execute(self, stmt: object, params: dict[str, Any] | None = None) -> None:
        self.locked = True

    async def rollback(self) -> None:
        self.rolled_back = True

    def add(self, row: Any) -> None:
        row.id = uuid.uuid4()
        self.added.append(row)
        self.rows[row.id] = row

    async def commit(self) -> None:
        self.commits += 1

    async def get(self, model: object, key: Any) -> Any:
        return self.rows.get(key)


@pytest.fixture(autouse=True)
def _rates(monkeypatch: pytest.MonkeyPatch) -> None:
    async def cap(db: Any) -> float:
        return 2.0

    monkeypatch.setattr(cost_guard, "get_daily_cap_usd", cap)


async def test_under_the_cap_reserves_first(monkeypatch: pytest.MonkeyPatch) -> None:
    db = FakeDB(spent=0.5)

    async def spent(db_: Any) -> float:
        return 0.5

    monkeypatch.setattr(cost_guard, "get_today_spend_usd", spent)
    reservation = await cost_guard.reserve_cloud_call(
        db, provider="claude", model="claude-haiku-5-5", estimated_usd=0.2
    )  # type: ignore[arg-type]
    assert reservation is not None and db.locked
    assert db.added[0].reserved is True and db.added[0].estimated_cost_usd == 0.2


async def test_passing_the_cap_reserves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    db = FakeDB(spent=1.95)

    async def spent(db_: Any) -> float:
        return 1.95

    monkeypatch.setattr(cost_guard, "get_today_spend_usd", spent)
    reservation = await cost_guard.reserve_cloud_call(
        db, provider="claude", model="claude-haiku-5-5", estimated_usd=0.2
    )  # type: ignore[arg-type]
    assert reservation is None
    assert db.added == [] and db.rolled_back


async def test_settle_replaces_the_estimate_with_the_real_cost() -> None:
    db = FakeDB(spent=0)
    db.add(
        cost_guard.ApiUsageLog(provider="claude", model="claude-haiku-5-5", estimated_cost_usd=0.9)
    )
    reservation = next(iter(db.rows))
    await cost_guard.settle_cloud_call(
        db,  # type: ignore[arg-type]
        reservation,
        provider="claude",
        model="claude-haiku-5-5",
        input_tokens=1000,
        output_tokens=1000,
    )
    row = db.rows[reservation]
    assert row.input_tokens == 1000 and row.output_tokens == 1000
    assert row.estimated_cost_usd == cost_guard.estimate_cost_usd(
        "claude", 1000, 1000, "claude-haiku-5-5"
    )
    assert row.reserved is False


async def test_a_failed_call_keeps_its_estimate() -> None:
    db = FakeDB(spent=0)
    db.add(
        cost_guard.ApiUsageLog(provider="claude", model="claude-haiku-5-5", estimated_cost_usd=0.9)
    )
    reservation = next(iter(db.rows))
    await cost_guard.settle_cloud_call(
        db,  # type: ignore[arg-type]
        reservation,
        provider="claude",
        model="claude-haiku-5-5",
        input_tokens=0,
        output_tokens=0,
        failed=True,
    )
    row = db.rows[reservation]
    assert row.estimated_cost_usd == 0.9 and row.reserved is False
