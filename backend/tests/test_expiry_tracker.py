"""Expiry dates: patterns, AI levels and privacy order, never overwriting the user, reminders."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from app.db.models import AssetStatus
from app.db.models_expiry import ExpiryStatus, TrackedExpiry
from app.modules.expiry_dates import tracker as et
from app.modules.expiry_dates.tracker import (
    classify_urgency,
    extract_expiry_regex,
    looks_like_expiry_document,
    parse_date_string,
    reminder_mark,
    run_expiry_reminders,
    save_expiry,
    validate_ai_answer,
)


@pytest.fixture(autouse=True)
def _no_category_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never_linked(db: object, asset_id: object) -> bool:
        return False

    monkeypatch.setattr(et, "linked_to_private_category", never_linked)


def _found(text: str, filename: str = "notes.txt") -> date | None:
    res = extract_expiry_regex(filename, text)
    return res["expires_on"] if res else None


# ------------------------------------------------------------------ patterns
def test_extracts_iso_and_dmy_expiry_dates() -> None:
    res1 = extract_expiry_regex(
        "passport_scan.pdf", "Republic Passport\nDate of Expiry: 15 Jun 2029\n"
    )
    assert res1 is not None
    assert res1["document_type"] == "PASSPORT"
    assert res1["expires_on"] == date(2029, 6, 15)

    res2 = extract_expiry_regex("car_insurance.pdf", "Auto Policy\nPolicy End: 2027-03-01")
    assert res2 is not None
    assert res2["document_type"] == "INSURANCE"
    assert res2["expires_on"] == date(2027, 3, 1)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Valid to: 2028-05-04", date(2028, 5, 4)),
        ("valid through 04/05/2028", date(2028, 5, 4)),
        ("Valid till 4 May 2028", date(2028, 5, 4)),
        ("Good until May 4, 2028", date(2028, 5, 4)),
        ("good thru 2028-05-04", date(2028, 5, 4)),
        ("Expiry: 2028-05-04", date(2028, 5, 4)),
        ("Expires 2028-05-04", date(2028, 5, 4)),
        ("EXP. 2028-05-04", date(2028, 5, 4)),
        ("End date: 2028-05-04", date(2028, 5, 4)),
        ("Renews on 2028-05-04", date(2028, 5, 4)),
        ("Renewal due: 2028-05-04", date(2028, 5, 4)),
        ("Next renewal 2028-05-04", date(2028, 5, 4)),
        ("Cover ends 2028-05-04", date(2028, 5, 4)),
        ("Coverage until 2028-05-04", date(2028, 5, 4)),
        ("Term ends 2028-05-04", date(2028, 5, 4)),
    ],
)
def test_more_keywords(text: str, expected: date) -> None:
    assert _found(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Expires on 12th March 2027", date(2027, 3, 12)),
        ("Expires on 3rd of March 2027", date(2027, 3, 3)),
        ("Expiry: March 2027", date(2027, 3, 31)),
        ("Exp 03/2027", date(2027, 3, 31)),
        ("Valid till 02/2028", date(2028, 2, 29)),
        ("Expires 15/06/29", date(2029, 6, 15)),
        ("Expiry date: 25/12/2027", date(2027, 12, 25)),
        ("Expiry date: 12/25/2027", date(2027, 12, 25)),
        ("Expiry date: 03/04/2027", date(2027, 4, 3)),
    ],
)
def test_more_date_shapes(text: str, expected: date) -> None:
    assert _found(text) == expected


def test_issue_birth_and_signing_dates_are_never_picked() -> None:
    only_other = "Date of issue: 2020-01-01\nDate of birth: 1990-05-05\nSigned on 2021-02-02"
    assert _found(only_other) is None
    mixed = f"{only_other}\nValid until: 2030-01-01"
    assert _found(mixed) == date(2030, 1, 1)


def test_latest_of_several_candidates_wins_with_snippet() -> None:
    text = "Warranty ends 2026-01-01.\nExtended cover ends 2028-09-09. Renews on 2027-06-30."
    res = extract_expiry_regex("warranty.pdf", text)
    assert res is not None
    assert res["expires_on"] == date(2028, 9, 9)
    assert "2028-09-09" in res["snippet"]


def test_out_of_range_and_impossible_dates_are_ignored() -> None:
    assert _found("Expires 1975-01-01") is None
    assert _found("Expires 2027-02-30") is None
    assert parse_date_string("not a date") is None


class _FakeDb:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self.rows = rows or []
        self.added: list[Any] = []
        self.commits = 0

    async def scalars(self, _stmt: Any) -> Any:
        return SimpleNamespace(all=lambda: list(self.rows))

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, _obj: Any) -> None:
        return None

    async def rollback(self) -> None:
        return None


def _asset(**kw: Any) -> Any:
    base = {
        "id": uuid.uuid4(),
        "filename": "car_insurance.pdf",
        "ext": ".pdf",
        "full_path": "/docs/car_insurance.pdf",
        "sha256": "a" * 64,
        "extracted_text_preview": "",
        "root_id": uuid.uuid4(),
        "work_level": "read",
        "status": AssetStatus.INDEXED,
    }
    return SimpleNamespace(**{**base, **kw})


async def test_dates_past_the_preview_are_found_in_chunk_text() -> None:
    asset = _asset(extracted_text_preview="Policy schedule, page one only.")
    db = _FakeDb(["Page 7 of the policy.\nCover ends 2029-02-01"])
    text = await et._asset_text(db, asset)  # type: ignore[arg-type]
    assert "Policy schedule" in text
    assert _found(text) == date(2029, 2, 1)


# ------------------------------------------------------------------ AI answers
def test_ai_answer_is_checked_strictly() -> None:
    text = "Policy valid until the first of March 2027."
    good = {
        "expires_on": "2027-03-01",
        "document_type": "insurance",
        "title": "Car",
        "evidence": "valid until  the first of March 2027",
    }
    status, found = validate_ai_answer(good, text)
    assert status == "ok" and found is not None
    assert found["expires_on"] == date(2027, 3, 1)
    assert found["document_type"] == "INSURANCE"

    assert validate_ai_answer({**good, "evidence": "made up quote"}, text)[0] == "invalid"
    assert validate_ai_answer({**good, "evidence": ""}, text)[0] == "invalid"
    assert validate_ai_answer({**good, "expires_on": "2027-02-30"}, text)[0] == "invalid"
    assert validate_ai_answer({**good, "expires_on": "1999-01-01"}, text)[0] == "invalid"
    assert validate_ai_answer({**good, "expires_on": "March 1 2027"}, text)[0] == "invalid"
    assert validate_ai_answer({}, text)[0] == "invalid"
    assert validate_ai_answer({"expires_on": None}, text) == ("none", None)
    # A photo with no text has no quote to check.
    assert validate_ai_answer({**good, "evidence": ""}, "")[0] == "ok"


def test_only_expiry_looking_documents_use_ai() -> None:
    assert looks_like_expiry_document("car_insurance.pdf", "")
    assert looks_like_expiry_document("scan.jpg", "Republic of X Passport")
    assert looks_like_expiry_document("a.txt", "Tenancy lease for the flat")
    assert not looks_like_expiry_document("notes.txt", "Shopping list and ideas")


# ------------------------------------------------------------------ levels and privacy
POLICY_TEXT = "Car insurance policy. Policy valid until the first of March 2027."
GOOD_ANSWER = {
    "expires_on": "2027-03-01",
    "document_type": "INSURANCE",
    "title": "Car insurance",
    "evidence": "valid until the first of March 2027",
}


class _Levels:
    """Fakes for every outside call; records which levels were used."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        self.claude_answer: Any = dict(GOOD_ANSWER)
        self.claude_error = False
        self.can_spend = True
        self.local_answer: Any = dict(GOOD_ANSWER)
        self.local_ready = True
        self.guard: str | None = None
        self.cache: dict[str, Any] | None = None
        self.cached_writes: list[dict[str, Any]] = []

        async def claude(**_kw: Any) -> tuple[Any, int, int]:
            self.calls.append("claude")
            if self.claude_error:
                raise RuntimeError("down")
            return self.claude_answer, 100, 20

        async def local(**_kw: Any) -> Any:
            self.calls.append("local")
            return self.local_answer

        async def reserve(_db: Any, **_kw: Any) -> uuid.UUID | None:
            return uuid.uuid4() if self.can_spend else None

        async def settle(_db: Any, _reservation: Any, **_kw: Any) -> None:
            self.calls.append("usage")

        async def model() -> str:
            return "text-model"

        async def ready(_model: str) -> bool:
            return self.local_ready

        async def guard(_db: Any) -> str | None:
            return self.guard

        async def cache_get(_sha: str | None) -> dict[str, Any] | None:
            return self.cache

        async def cache_put(_sha: str | None, entry: dict[str, Any]) -> None:
            self.cached_writes.append(entry)

        monkeypatch.setattr(et.settings, "anthropic_api_key", "test-key")
        monkeypatch.setattr(et, "extract_expiry_with_claude", claude)
        monkeypatch.setattr(et, "extract_expiry_locally", local)
        monkeypatch.setattr(et, "reserve_cloud_call", reserve)
        monkeypatch.setattr(et, "settle_cloud_call", settle)
        monkeypatch.setattr(et, "current_model", model)
        monkeypatch.setattr(et, "local_ai_ready", ready)
        monkeypatch.setattr(et, "check_guard", guard)
        monkeypatch.setattr(et, "_cache_get", cache_get)
        monkeypatch.setattr(et, "_cache_put", cache_put)


async def _run(
    lv: _Levels, text: str = POLICY_TEXT, *, local_only: bool = False, **asset_kw: Any
) -> tuple[Any, str]:
    return await et.find_expiry(
        None,  # type: ignore[arg-type]
        _asset(**asset_kw),
        text,
        root_local_only=local_only,
    )


async def test_normal_file_uses_claude_first(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    found, method = await _run(lv)
    assert method == "claude" and found["expires_on"] == date(2027, 3, 1)
    assert lv.calls == ["claude", "usage"]
    assert lv.cached_writes and lv.cached_writes[0]["status"] == "ok"


async def test_private_folder_never_reaches_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    found, method = await _run(lv, local_only=True)
    assert method == "local_ai" and found is not None
    assert lv.calls == ["local"]


async def test_sensitive_text_never_reaches_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    monkeypatch.setattr(et, "detect_sensitivity", lambda *_a: True)
    _, method = await _run(lv)
    assert method == "local_ai" and "claude" not in lv.calls


async def test_passport_is_always_private(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    text = "Republic Passport. Valid until the first of March 2027."
    lv.local_answer = {**GOOD_ANSWER, "evidence": "Valid until the first of March 2027"}
    _, method = await _run(lv, text, filename="scan.pdf")
    assert method == "local_ai" and "claude" not in lv.calls


@pytest.mark.parametrize("why", ["error", "cap", "refusal", "bad_answer"])
async def test_claude_trouble_falls_to_local_ai(monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    lv = _Levels(monkeypatch)
    if why == "error":
        lv.claude_error = True
    elif why == "cap":
        lv.can_spend = False
    elif why == "refusal":
        lv.claude_answer = {}
    else:
        lv.claude_answer = {**GOOD_ANSWER, "evidence": "invented quote"}
    found, method = await _run(lv)
    assert method == "local_ai" and found is not None
    assert "local" in lv.calls


async def test_no_ai_available_uses_patterns(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    lv.claude_error = True
    lv.local_ready = False
    text = "Car insurance policy\nPolicy End: 2027-03-01"
    found, method = await _run(lv, text)
    assert method == "patterns" and found["expires_on"] == date(2027, 3, 1)
    assert "local" not in lv.calls


async def test_busy_computer_skips_ai_and_does_not_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lv = _Levels(monkeypatch)
    lv.guard = "busy"
    text = "Passport. Expires on 2029-06-15"
    found, method = await _run(lv, text, local_only=True)
    assert method == "patterns" and found["expires_on"] == date(2029, 6, 15)
    assert lv.calls == [] and lv.cached_writes == []


async def test_running_heavy_task_skips_local_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    await et.heavy_lock.acquire()
    try:
        _, method = await _run(lv, "Passport. Expires on 2029-06-15", local_only=True)
    finally:
        et.heavy_lock.release()
    assert method == "patterns" and lv.calls == []


async def test_fake_evidence_from_local_ai_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    lv.local_answer = {**GOOD_ANSWER, "evidence": "not in the document"}
    found, method = await _run(lv, local_only=True)
    assert found is None and method == "none"


async def test_cache_hit_skips_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    lv.cache = {
        "status": "ok",
        "method": "claude",
        "finding": {
            "expires_on": "2027-03-01",
            "document_type": "INSURANCE",
            "snippet": "x",
            "title": None,
        },
    }
    found, method = await _run(lv)
    assert method == "claude" and found["expires_on"] == date(2027, 3, 1)
    assert lv.calls == []


async def test_claude_says_none_does_not_ask_local_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lv = _Levels(monkeypatch)
    lv.claude_answer = {"expires_on": None}
    found, method = await _run(lv, "Car insurance policy with no dates")
    assert found is None and method == "none"
    assert "local" not in lv.calls
    assert lv.cached_writes == [{"status": "none"}]


async def test_ordinary_files_never_use_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    lv = _Levels(monkeypatch)
    found, method = await _run(lv, "Shopping list. Valid until 2027-01-01", filename="notes.txt")
    assert method == "patterns" and found is not None and lv.calls == []


# ------------------------------------------------------------------ never overwrite the user
def _row(asset_id: Any, **kw: Any) -> TrackedExpiry:
    base: dict[str, Any] = {
        "asset_id": asset_id,
        "document_type": "OTHER",
        "title": "Doc",
        "expires_on": date(2026, 1, 1),
        "status": ExpiryStatus.ACTIVE,
        "verified_by_user": False,
        "reminder_days_before": 90,
    }
    return TrackedExpiry(**{**base, **kw})


NEW = {"document_type": "INSURANCE", "expires_on": date(2030, 1, 1), "snippet": "s", "title": "T"}


@pytest.mark.parametrize(
    "kw",
    [
        {"verified_by_user": True},
        {"status": ExpiryStatus.DISMISSED},
        {"status": ExpiryStatus.RENEWED},
    ],
)
async def test_user_owned_rows_are_never_changed(kw: dict[str, Any]) -> None:
    asset = _asset()
    row = _row(asset.id, **kw)
    db = _FakeDb([row])
    entry, changed = await save_expiry(db, asset, dict(NEW))  # type: ignore[arg-type]
    assert entry is row and not changed
    assert row.expires_on == date(2026, 1, 1) and db.commits == 0 and not db.added


async def test_active_row_updates_only_when_the_date_differs() -> None:
    asset = _asset()
    row = _row(asset.id)
    db = _FakeDb([row])
    _entry, changed = await save_expiry(db, asset, dict(NEW))  # type: ignore[arg-type]
    assert changed and row.expires_on == date(2030, 1, 1) and db.commits == 1

    again = await save_expiry(db, asset, dict(NEW))  # type: ignore[arg-type]
    assert again[1] is False and db.commits == 1
    assert not db.added


async def test_new_file_gets_one_row() -> None:
    asset = _asset()
    db = _FakeDb([])
    entry, changed = await save_expiry(db, asset, dict(NEW))  # type: ignore[arg-type]
    assert changed and db.added == [entry] and entry.title == "T"


# ------------------------------------------------------------------ job hook
@pytest.mark.parametrize(
    ("level", "runs"),
    [("read", True), ("full", True), ("list", False), ("skip", False), (None, False)],
)
async def test_job_hook_runs_only_for_read_and_full(
    monkeypatch: pytest.MonkeyPatch, level: str | None, runs: bool
) -> None:
    from app.workers import arq_worker

    calls: list[Any] = []

    async def fake(db: Any, asset: Any, **kw: Any) -> None:
        calls.append(kw)

    monkeypatch.setattr(arq_worker, "detect_expiry_for_asset", fake)
    await arq_worker._detect_expiry_safely(_FakeDb(), _asset(work_level=level))  # type: ignore[arg-type]
    assert bool(calls) is runs


async def test_job_hook_never_fails_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.workers import arq_worker

    async def boom(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("anything")

    monkeypatch.setattr(arq_worker, "detect_expiry_for_asset", boom)
    await arq_worker._detect_expiry_safely(_FakeDb(), _asset())  # type: ignore[arg-type]


def test_reminder_job_is_scheduled_daily_at_eight() -> None:
    from app.workers.arq_worker import WorkerSettings, expiry_reminder_job

    assert expiry_reminder_job in WorkerSettings.functions
    cron_job = next(c for c in WorkerSettings.cron_jobs if c.coroutine is expiry_reminder_job)
    assert cron_job.hour == 8 and cron_job.minute == 0


# ------------------------------------------------------------------ reminders
def test_urgency_tiers() -> None:
    assert classify_urgency(-2) == "EXPIRED"
    assert classify_urgency(5) == "CRITICAL"
    assert classify_urgency(21) == "URGENT"
    assert classify_urgency(60) == "UPCOMING"
    assert classify_urgency(180) == "OK"


def test_reminder_marks() -> None:
    assert reminder_mark(100, 90) is None
    assert reminder_mark(90, 90) == 90
    assert reminder_mark(45, 90) == 90
    assert reminder_mark(30, 90) == 30
    assert reminder_mark(8, 90) == 30
    assert reminder_mark(7, 90) == 7
    assert reminder_mark(1, 90) == 7
    assert reminder_mark(0, 90) == 0
    assert reminder_mark(-1, 90) is None
    assert reminder_mark(20, 14) == 30  # the 30-day mark still fires for a short window


async def test_reminders_send_once_per_row_and_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    today = date(2027, 1, 1)
    rows = [
        _row(uuid.uuid4(), title="Far", expires_on=date(2027, 8, 1)),
        _row(uuid.uuid4(), title="In window", expires_on=date(2027, 3, 1)),  # 59 days
        _row(uuid.uuid4(), title="Soon", expires_on=date(2027, 1, 6)),  # 5 days
        _row(uuid.uuid4(), title="Today", expires_on=today),
        _row(uuid.uuid4(), title="Past", expires_on=date(2026, 12, 1)),
    ]
    for r in rows:
        r.id = uuid.uuid4()
    seen: set[str] = set()
    sent: list[dict[str, Any]] = []

    async def claim(row_id: Any, expires_on: date, mark: int) -> bool:
        key = f"{row_id}:{expires_on}:{mark}"
        if key in seen:
            return False
        seen.add(key)
        return True

    async def publish(event_type: str, title: str, detail: str = "", **kw: Any) -> None:
        sent.append({"type": event_type, "title": title, **kw})

    monkeypatch.setattr(et, "_claim_reminder", claim)
    monkeypatch.setattr(et, "publish_event", publish)

    db = _FakeDb(rows)
    assert await run_expiry_reminders(db, today=today) == 3  # type: ignore[arg-type]
    assert {e["title"].split(" expires")[0] for e in sent} == {"In window", "Soon", "Today"}
    assert all(e["type"] == "EXPIRY_REMINDER" for e in sent)
    assert next(e for e in sent if e["title"].startswith("Soon"))["severity"] == "warning"
    assert await run_expiry_reminders(db, today=today) == 0  # type: ignore[arg-type]
