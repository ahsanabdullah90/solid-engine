"""Switching a module through the API: who may, what else goes with it, and what is recorded.

Needs a disposable database: RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains "test".
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import settings
from app.db.models import AuditLog, Base
from app.db.models_incidents import IncidentSeverity, SystemIncident
from app.db.models_system import AppSetting
from app.db.session import AsyncSessionLocal, create_tables_dev, engine
from app.main import app
from app.module_registry import MODULES
from app.modules.vault.personal_vault import vault_session
from app.services import module_state

_DB_NAME = make_url(settings.database_url).database or ""
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS", "0") != "1" or "test" not in _DB_NAME.lower(),
    reason="Set RUN_DB_TESTS=1 and a DATABASE_URL whose database name contains 'test'.",
)

EVERY_KEY = {m.key for m in MODULES}


@pytest.fixture(autouse=True)
async def _database() -> AsyncIterator[None]:
    await engine.dispose(close=False)  # drop connections another test's loop left behind
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await create_tables_dev()
    yield
    vault_session.lock()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _call(method: str, path: str, header: bool = True, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    headers = {"x-solid-request": "1"} if header else {}
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers=headers
    ) as client:
        return await client.request(method, path, **kwargs)


async def _switch(key: str, on: bool, **more: Any) -> httpx.Response:
    return await _call("PUT", f"/api/modules/{key}", json={"on": on, **more})


async def _off() -> set[str]:
    body = (await _call("GET", "/api/modules")).json()
    return {m["key"] for m in body["modules"] if not m["on"]}


async def _audit() -> list[tuple[str, str]]:
    async with AsyncSessionLocal() as db:
        rows = await db.scalars(select(AuditLog).order_by(AuditLog.created_at))
        return [(row.action_type, row.details.get("module", "")) for row in rows]


async def test_each_change_is_recorded_once() -> None:
    assert (await _switch("duplicates", False)).status_code == 200
    assert (await _switch("duplicates", False)).status_code == 200  # nothing changes
    assert await _off() == {"duplicates"}
    assert (await _call("GET", "/api/duplicates")).json() == {
        "detail": "This feature is switched off.",
        "module": "duplicates",
    }
    assert (await _switch("duplicates", True)).status_code == 200
    assert await _off() == set()
    assert await _audit() == [
        ("MODULE_SWITCHED_OFF", "duplicates"),
        ("MODULE_SWITCHED_ON", "duplicates"),
    ]


async def test_only_the_control_center_may_switch() -> None:
    answer = await _call("PUT", "/api/modules/duplicates", header=False, json={"on": False})
    assert answer.status_code == 403
    assert await _off() == set()


@pytest.mark.parametrize("key", ["quarantine", "system-check", "approvals", "nothing"])
async def test_a_key_that_is_not_a_module_is_refused(key: str) -> None:
    assert (await _switch(key, False)).status_code == 404
    assert await _audit() == []


async def test_a_value_that_is_not_true_or_false_is_refused() -> None:
    answer = await _call("PUT", "/api/modules/duplicates", json={"on": "no"})
    assert answer.status_code == 422
    assert await _off() == set()


async def test_search_off_takes_chat_with_it_after_asking() -> None:
    asked = await _switch("search", False)
    assert asked.status_code == 409
    assert asked.json()["also"] == ["chat"]
    assert "module" not in asked.json()  # not a "switched off" refusal
    assert await _off() == set()

    assert (await _switch("search", False, with_others=True)).status_code == 200
    assert await _off() == {"search", "chat"}
    assert [module for _, module in await _audit()] == ["search", "chat"]


async def test_chat_on_while_search_is_off_offers_both() -> None:
    await _switch("search", False, with_others=True)
    asked = await _switch("chat", True)
    assert asked.status_code == 409
    assert asked.json()["also"] == ["search"]
    assert (await _switch("chat", True, with_others=True)).status_code == 200
    assert await _off() == set()
    # Search alone may be on without Chat.
    await _switch("search", False, with_others=True)
    assert (await _switch("search", True)).status_code == 200
    assert await _off() == {"chat"}


async def test_switching_the_vault_off_locks_it_at_once() -> None:
    vault_session.unlock("a long passphrase")
    assert (await _switch("vault", False)).status_code == 200
    assert not vault_session.is_unlocked()
    assert (
        await _call("POST", "/api/vault/unlock", json={"passphrase": "a long passphrase"})
    ).status_code == 200


async def test_another_switch_leaves_an_unlocked_vault_alone() -> None:
    await _switch("vault", False)
    vault_session.unlock("a long passphrase")  # to get a sealed file out
    assert (await _switch("duplicates", False)).status_code == 200
    assert (await _switch("vault", False)).status_code == 200  # already off
    assert vault_session.is_unlocked()


async def test_two_switches_at_the_same_moment_do_not_overwrite_each_other() -> None:
    keys = ["duplicates", "rules", "vault", "backups", "timeline", "sorting"]
    answers = await asyncio.gather(*(_switch(key, False) for key in keys))
    assert [a.status_code for a in answers] == [200] * len(keys)
    assert await _off() == set(keys)


async def test_a_broken_list_shows_all_off_and_one_switch_mends_it() -> None:
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value="nonsense"))
        db.add(
            SystemIncident(
                service="worker",
                severity=IncidentSeverity.ERROR,
                error_code="MODULE_STATE_UNREADABLE",
                message="x",
            )
        )
        await db.commit()
    assert await _off() == EVERY_KEY  # never taken as on
    assert (await _call("GET", "/api/modules")).json()["readable"] is False
    vault_session.unlock("a long passphrase")

    assert (await _switch("duplicates", True)).status_code == 200

    assert await _off() == EVERY_KEY - {"duplicates"}
    assert (await _call("GET", "/api/modules")).json()["readable"] is True
    assert not vault_session.is_unlocked()
    async with AsyncSessionLocal() as db:
        incident = await db.scalar(select(SystemIncident))
        repaired = await db.scalar(
            select(AuditLog).where(AuditLog.action_type == "MODULE_LIST_REPAIRED")
        )
    assert repaired.details == {"off": [m.name for m in MODULES if m.key != "duplicates"]}
    assert incident.resolved_at is not None  # a later break is reported again


async def _system_check() -> tuple[dict[str, Any], set[str]]:
    report = (await _call("GET", "/api/system/check")).json()
    return {m["key"]: m for m in report["modules"]}, {r["id"] for r in report["recommendations"]}


async def test_system_check_says_which_features_are_switched_off() -> None:
    before, _ = await _system_check()
    for key in ("backups", "cloud-storage", "expiry-dates", "vault"):
        assert (await _switch(key, False)).status_code == 200
    modules, advice = await _system_check()
    assert (modules["backups"]["level"], modules["backups"]["now"]) == ("off", "Backups are off.")
    assert modules["cloud"]["now"] == modules["expiry"]["now"] == "Switched off in this app."
    assert modules["cloud"]["addon"] is None
    assert "Sealed files can still be unlocked" in modules["vault"]["now"]
    assert modules["duplicates"] == before["duplicates"]  # what is on reads as before
    assert modules["database"] == before["database"]
    assert "backups" not in advice  # no advice pointing at a page that is switched off


async def test_system_check_says_paused_when_the_list_cannot_be_read() -> None:
    before, _ = await _system_check()
    async with AsyncSessionLocal() as db:
        await db.merge(AppSetting(key=module_state.OFF_KEY, value="nonsense"))
        await db.commit()
    modules, _ = await _system_check()
    assert modules["search"]["now"] == "Paused."
    assert modules["search"]["why"] == "The on/off list could not be read."
    assert modules["reading"] == before["reading"]  # not something that can be switched off
