"""Step 6: adaptive duplicates (no network, no database)."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from read_state import READ_CLEAN
from sqlalchemy.dialects import postgresql

from app.db.models import AssetStatus, DuplicateMatchType
from app.modules.duplicates import compare as duplicate_compare
from app.modules.duplicates import dedup
from app.modules.duplicates import near as near_dedup
from app.modules.duplicates import sweep as duplicate_sweep
from app.modules.duplicates.routes import generate_near_duplicate_diff
from app.modules.system_check import check as system_check
from app.modules.system_check.check import SystemProfile, assess_modules
from app.services.cloud_door import OverDailyLimit
from app.services.privacy import GateAnswer
from app.services.workload import WorkLevel


@pytest.fixture(autouse=True)
def _no_category_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never_linked(db: object, asset_id: object) -> bool:
        return False

    async def no_copies(db: object, assets: object) -> set:
        return set()

    monkeypatch.setattr(duplicate_compare, "linked_to_private_category", never_linked)
    monkeypatch.setattr(duplicate_compare, "held_by_a_copy", no_copies)


BARE = SystemProfile(os_name="Windows 11", cpu_threads=8, ram_gb=15.0)


def _asset(**kw) -> SimpleNamespace:
    base = {
        "id": uuid.uuid4(),
        "root_id": uuid.uuid4(),
        "status": AssetStatus.INDEXED,
        "size_bytes": 100,
        "fast_hash": "f",
        "sha256": None,
        "full_path": "/data/a.txt",
        "filename": "a.txt",
        "ext": ".txt",
        "file_created_at": None,
        "file_modified_at": datetime(2026, 1, 1, tzinfo=UTC),
        "extracted_text_preview": "alpha beta gamma delta epsilon zeta eta theta iota kappa",
        "perceptual_hash": None,
        "work_level": "full",
        "embedding": None,
        "embedding_model": None,
        **READ_CLEAN,
    }
    base.update(kw)
    if "read_sha256" not in kw:
        base["read_sha256"] = base["sha256"] = base["sha256"] or READ_CLEAN["sha256"]
    return SimpleNamespace(**base)


class _Nested:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        return False


def _db() -> AsyncMock:
    db = AsyncMock()
    db.begin_nested = MagicMock(return_value=_Nested())
    return db


# ---------------------------------------------------------------- 1. work levels
def test_list_level_constant_matches_workload() -> None:
    assert dedup._LIST_LEVEL == WorkLevel.LIST.value


@pytest.mark.asyncio
async def test_list_only_file_is_not_hashed_for_exact_duplicates() -> None:
    db = _db()
    with patch.object(dedup, "compute_fast_hash") as hasher:
        result = await dedup.detect_exact_duplicates(db, _asset(work_level="list", fast_hash=None))
    assert result is None
    db.scalars.assert_not_awaited()
    hasher.assert_not_called()


# ---------------------------------------------------------------- 3. similar photos
@pytest.mark.asyncio
async def test_sql_photo_query_uses_bit_count_and_guards_bad_hashes() -> None:
    captured: list[object] = []

    async def fake_execute(stmt: object) -> SimpleNamespace:
        captured.append(stmt)
        return SimpleNamespace(all=lambda: [])

    db = _db()
    db.execute = fake_execute
    anchor = _asset(perceptual_hash="ffffffffffffffff", sha256="abc")
    assert await near_dedup._sql_near_images(db, anchor, 4, 5) == []
    sql = str(captured[0].compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined]
    assert "bit_count" in sql and "BIT(64)" in sql
    assert "~" in sql  # malformed hashes are filtered
    assert "LIMIT" in sql

    bad = _asset(perceptual_hash="short")
    assert await near_dedup._sql_near_images(db, bad, 4, 5) == []
    assert len(captured) == 1  # no query for a malformed anchor hash


@pytest.mark.asyncio
async def test_photos_use_sql_path_and_fall_back_to_python_loop() -> None:
    anchor = _asset(perceptual_hash="ffffffffffffffff")
    other = _asset(perceptual_hash="fffffffffffffffe")
    group = SimpleNamespace(id=uuid.uuid4())

    db = _db()
    with (
        patch.object(near_dedup, "_sql_near_images", AsyncMock(return_value=[(other, 0.98)])),
        patch.object(near_dedup, "_python_near_images", AsyncMock()) as slow,
        patch.object(near_dedup, "_upsert_near_group", AsyncMock(return_value=group)) as up,
    ):
        assert await near_dedup.detect_near_image_duplicates(db, anchor) is group
    slow.assert_not_awaited()
    assert up.await_args.kwargs["match_type"] == DuplicateMatchType.NEAR_IMAGE

    with (
        patch.object(near_dedup, "_sql_near_images", AsyncMock(side_effect=RuntimeError("sqlite"))),
        patch.object(
            near_dedup, "_python_near_images", AsyncMock(return_value=[(other, 0.98)])
        ) as slow,
        patch.object(near_dedup, "_upsert_near_group", AsyncMock(return_value=group)),
    ):
        assert await near_dedup.detect_near_image_duplicates(db, anchor) is group
    slow.assert_awaited_once()


@pytest.mark.asyncio
async def test_python_photo_loop_respects_limit_and_threshold() -> None:
    anchor = _asset(perceptual_hash="ffffffffffffffff", sha256="x")
    close = uuid.uuid4()
    rows = [
        (close, "fffffffffffffffe", "y"),
        (uuid.uuid4(), "0000000000000000", "z"),
        (uuid.uuid4(), "ffffffffffffffff", "x"),  # same file content: skipped
    ]
    db = _db()
    db.execute = AsyncMock(return_value=SimpleNamespace(all=lambda: rows))
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [_asset(id=close)]))
    matches = await near_dedup._python_near_images(db, anchor, 4, 5)
    assert [(m.id, s) for m, s in matches] == [(close, round(1 - 1 / 64, 4))]


# ---------------------------------------------------------------- 4. similar text
@pytest.mark.asyncio
async def test_text_uses_keyword_candidates_not_newest_500() -> None:
    text = "the quick brown fox jumps over the lazy dog near the river bank today"
    anchor = _asset(extracted_text_preview=text)
    cand_id = uuid.uuid4()
    db = _db()
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [_asset(id=cand_id)]))
    group = SimpleNamespace(id=uuid.uuid4())
    with (
        patch.object(
            near_dedup, "_keyword_candidates", AsyncMock(return_value=[(cand_id, "s", text)])
        ),
        patch.object(near_dedup, "_recent_candidates", AsyncMock()) as recent,
        patch.object(near_dedup, "_upsert_near_group", AsyncMock(return_value=group)) as up,
    ):
        assert await near_dedup.detect_near_text_duplicates(db, anchor) is group
    recent.assert_not_awaited()
    assert up.await_args.kwargs["match_type"] == DuplicateMatchType.NEAR_TEXT


@pytest.mark.asyncio
async def test_text_falls_back_to_newest_files_when_keyword_search_fails() -> None:
    text = "the quick brown fox jumps over the lazy dog near the river bank today"
    anchor = _asset(extracted_text_preview=text)
    cand_id = uuid.uuid4()
    db = _db()
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [_asset(id=cand_id)]))
    group = SimpleNamespace(id=uuid.uuid4())
    with (
        patch.object(near_dedup, "_keyword_candidates", AsyncMock(side_effect=RuntimeError("x"))),
        patch.object(
            near_dedup, "_recent_candidates", AsyncMock(return_value=[(cand_id, "s", text)])
        ) as recent,
        patch.object(near_dedup, "_upsert_near_group", AsyncMock(return_value=group)),
    ):
        assert await near_dedup.detect_near_text_duplicates(db, anchor) is group
    recent.assert_awaited_once()


@pytest.mark.asyncio
async def test_text_threshold_comes_from_settings() -> None:
    text = "the quick brown fox jumps over the lazy dog near the river bank today"
    anchor = _asset(extracted_text_preview=text)
    cand_id = uuid.uuid4()
    other = text.replace("today", "tomorrow morning")  # similar, not identical
    db = _db()
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [_asset(id=cand_id)]))
    with (
        patch.object(
            near_dedup, "_keyword_candidates", AsyncMock(return_value=[(cand_id, "s", other)])
        ),
        patch.object(near_dedup.settings, "near_text_similarity_cpu", 0.99),
        patch.object(near_dedup, "_upsert_near_group", AsyncMock()) as up,
    ):
        assert await near_dedup.detect_near_text_duplicates(db, anchor) is None
    up.assert_not_awaited()


def test_text_similarity_override_beats_model_default() -> None:
    assert near_dedup.text_similarity_threshold("unknown-model") == 0.94
    with patch.object(near_dedup.settings, "near_text_similarity", 0.5):
        assert near_dedup.text_similarity_threshold("unknown-model") == 0.5


# ---------------------------------------------------------------- 5. catch-up sweep
class _Redis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str) -> None:
        self.data[key] = value


def _factory(batches: list[list[SimpleNamespace]]):
    queue = list(batches)

    @asynccontextmanager
    async def session():
        db = AsyncMock()
        batch = queue.pop(0) if queue else []
        db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: batch))
        yield db

    return session


def _swept(n: int) -> list[SimpleNamespace]:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    return [_asset(created_at=base + timedelta(minutes=i)) for i in range(n)]


@pytest.mark.asyncio
async def test_sweep_processes_batches_and_saves_cursor() -> None:
    redis = _Redis()
    first, second = _swept(2), _swept(1)
    blocked = AsyncMock(return_value=None)
    with (
        patch.object(duplicate_sweep, "AsyncSessionLocal", _factory([first, second, []])),
        patch.object(duplicate_sweep, "detect_near_text_duplicates", AsyncMock(return_value=None)),
        patch.object(duplicate_sweep, "detect_near_image_duplicates", AsyncMock()),
    ):
        out = await duplicate_sweep.run_duplicate_sweep(redis, model="m1", blocked=blocked, batch=2)
    assert out["checked"] == 3 and out["stopped"] == "done"
    saved = json.loads(redis.data[duplicate_sweep.CURSOR_KEY])
    assert saved["model"] == "m1" and saved["asset_id"] == str(second[0].id)
    assert blocked.await_count == 2  # re-checked before every batch after the first


@pytest.mark.asyncio
async def test_sweep_stops_when_computer_is_busy_and_resumes_from_cursor() -> None:
    redis = _Redis()
    first = _swept(2)
    with (
        patch.object(duplicate_sweep, "AsyncSessionLocal", _factory([first])),
        patch.object(duplicate_sweep, "detect_near_text_duplicates", AsyncMock(return_value=None)),
        patch.object(duplicate_sweep, "detect_near_image_duplicates", AsyncMock()),
    ):
        out = await duplicate_sweep.run_duplicate_sweep(
            redis, model="m1", blocked=AsyncMock(return_value="busy"), batch=2
        )
    assert out["checked"] == 2 and out["stopped"] == "busy"
    cursor = duplicate_sweep._load_cursor(redis.data[duplicate_sweep.CURSOR_KEY], "m1")
    assert cursor is not None and cursor[1] == first[1].id
    # A different search model starts over.
    assert duplicate_sweep._load_cursor(redis.data[duplicate_sweep.CURSOR_KEY], "m2") is None
    assert duplicate_sweep._load_cursor(None, "m1") is None
    assert duplicate_sweep._load_cursor("not json", "m1") is None


@pytest.mark.asyncio
async def test_sweep_stops_after_budget() -> None:
    redis = _Redis()
    with (
        patch.object(duplicate_sweep, "AsyncSessionLocal", _factory([_swept(3)])),
        patch.object(duplicate_sweep, "detect_near_text_duplicates", AsyncMock(return_value=None)),
        patch.object(duplicate_sweep, "detect_near_image_duplicates", AsyncMock()),
    ):
        out = await duplicate_sweep.run_duplicate_sweep(
            redis, model=None, blocked=AsyncMock(return_value=None), batch=3, budget_seconds=-1
        )
    assert out["checked"] == 0
    assert duplicate_sweep.CURSOR_KEY not in redis.data


# ---------------------------------------------------------------- 6. comparison
@pytest.fixture(autouse=True)
def _no_private_folder_around(monkeypatch: pytest.MonkeyPatch) -> None:
    """The database here is made up; `test_private_inside_open.py` tests the real look."""
    monkeypatch.setattr(duplicate_compare, "private_folders", AsyncMock(return_value=[]))


def _group(*, summary: str | None = None, keep_private: bool = False):
    root_id = uuid.uuid4()
    a = _asset(
        root_id=root_id,
        filename="report_v2.txt",
        full_path="/data/final/report_v2.txt",
        extracted_text_preview="Total budget is 500\nApproved by Sam\nDone",
        size_bytes=2048,
        sha256="aa",
    )
    b = _asset(
        root_id=root_id,
        filename="report.txt",
        full_path="/data/old/report.txt",
        extracted_text_preview="Total budget is 450\nApproved by Sam\nDone",
        size_bytes=1024,
        sha256="bb",
        file_modified_at=datetime(2025, 5, 1, tzinfo=UTC),
    )
    group = SimpleNamespace(
        id=uuid.uuid4(),
        canonical_asset_id=a.id,
        diff_summary=summary,
        members=[SimpleNamespace(asset_id=b.id), SimpleNamespace(asset_id=a.id)],
    )
    root = SimpleNamespace(id=root_id, local_only=keep_private)
    db = _db()
    db.scalar = AsyncMock(return_value=group)
    db.scalars = AsyncMock(side_effect=[SimpleNamespace(all=lambda: [a, b]), [root]])
    return db, group, a, b


@pytest.mark.asyncio
async def test_compare_without_key_or_local_ai_gives_plain_summary() -> None:
    db, group, _a, _b = _group()
    with (
        patch.object(duplicate_compare.settings, "anthropic_api_key", None),
        patch.object(duplicate_compare, "_compare_with_local_ai", AsyncMock(return_value=None)),
    ):
        res = await generate_near_duplicate_diff(group.id, db=db)
    assert res["method"] == "plain"
    text = res["analysis"]["diff_summary"]
    assert "report.txt" in text and "1.0 KB vs 2.0 KB" in text and "%" in text
    assert "500" in text and "450" in text
    assert res["analysis"]["recommended_keep"] == "report_v2.txt"  # the canonical file
    shown, meta = duplicate_compare.unpack_summary(group.diff_summary)
    assert shown == text and meta and meta["method"] == "plain"
    db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_compare_uses_claude_for_normal_files() -> None:
    db, group, _a, _b = _group()
    claude = AsyncMock(
        return_value=(
            {"diff_summary": "Budget changed.", "recommended_keep": "B", "rationale": "older"},
            10,
            5,
        )
    )
    with (
        patch.object(duplicate_compare.settings, "anthropic_api_key", "sk-test"),
        patch.object(duplicate_compare, "compare_near_duplicates_with_claude", claude),
    ):
        res = await duplicate_compare.compare_group(db, group.id)
    assert res is not None and res["method"] == "claude"
    assert res["analysis"]["recommended_keep"] == "report.txt"
    claude.assert_awaited_once()
    assert claude.await_args.kwargs["answer"] == GateAnswer(private=False)


@pytest.mark.asyncio
async def test_claude_error_or_spend_cap_falls_back() -> None:
    for claude in (
        AsyncMock(side_effect=RuntimeError("boom")),
        AsyncMock(side_effect=OverDailyLimit("limit")),
        AsyncMock(return_value=({}, 1, 1)),  # refusal / unusable answer
    ):
        db, group, _a, _b = _group()
        with (
            patch.object(duplicate_compare.settings, "anthropic_api_key", "sk-test"),
            patch.object(duplicate_compare, "compare_near_duplicates_with_claude", claude),
            patch.object(duplicate_compare, "_compare_with_local_ai", AsyncMock(return_value=None)),
        ):
            res = await duplicate_compare.compare_group(db, group.id)
        assert res is not None and res["method"] == "plain"


@pytest.mark.asyncio
async def test_no_key_uses_local_ai_when_ready() -> None:
    db, group, _a, _b = _group()
    local = {"diff_summary": "Budget differs.", "recommended_keep": "A", "rationale": "newer"}
    with (
        patch.object(duplicate_compare.settings, "anthropic_api_key", None),
        patch.object(duplicate_compare, "current_model", AsyncMock(return_value="qwen")),
        patch.object(duplicate_compare, "local_ai_ready", AsyncMock(return_value=True)),
        patch.object(duplicate_compare, "compare_locally", AsyncMock(return_value=local)),
    ):
        res = await duplicate_compare.compare_group(db, group.id)
    assert res is not None and res["method"] == "local_ai"
    assert res["analysis"]["recommended_keep"] == "report_v2.txt"


@pytest.mark.asyncio
async def test_private_group_never_reaches_claude_but_may_use_local_ai() -> None:
    db, group, _a, _b = _group(keep_private=True)
    claude = AsyncMock()
    local = {"diff_summary": "Private diff.", "recommended_keep": "A", "rationale": "x"}
    with (
        patch.object(duplicate_compare.settings, "anthropic_api_key", "sk-test"),
        patch.object(duplicate_compare, "compare_near_duplicates_with_claude", claude),
        patch.object(duplicate_compare, "current_model", AsyncMock(return_value="qwen")),
        patch.object(duplicate_compare, "local_ai_ready", AsyncMock(return_value=True)),
        patch.object(duplicate_compare, "compare_locally", AsyncMock(return_value=local)),
    ):
        res = await duplicate_compare.compare_group(db, group.id)
    claude.assert_not_awaited()
    assert res is not None and res["method"] == "local_ai" and res["private"] is True


@pytest.mark.asyncio
async def test_saved_summary_is_reused_until_a_member_changes() -> None:
    db, group, a, b = _group()
    group.diff_summary = duplicate_compare.pack_summary(
        "Old text.",
        {
            "fp": duplicate_compare.fingerprint([a, b]),
            "method": "claude",
            "keep": "report.txt",
            "rationale": "r",
        },
    )
    with patch.object(duplicate_compare.settings, "anthropic_api_key", "sk-test"):
        res = await generate_near_duplicate_diff(group.id, db=db)
    assert res["method"] == "saved" and res["original_method"] == "claude"
    assert res["analysis"]["diff_summary"] == "Old text."
    db.commit.assert_not_awaited()

    # The file changed: the saved summary is stale, a new one is made.
    db2, group2, _a2, _b2 = _group()
    group2.diff_summary = duplicate_compare.pack_summary(
        "Old text.", {"fp": "stale", "method": "claude", "keep": "x", "rationale": "r"}
    )
    with (
        patch.object(duplicate_compare.settings, "anthropic_api_key", None),
        patch.object(duplicate_compare, "_compare_with_local_ai", AsyncMock(return_value=None)),
    ):
        res2 = await duplicate_compare.compare_group(db2, group2.id)
    assert res2 is not None and res2["method"] == "plain"


@pytest.mark.asyncio
async def test_diff_route_404_for_missing_group() -> None:
    from fastapi import HTTPException

    db = _db()
    db.scalar = AsyncMock(return_value=None)
    with pytest.raises(HTTPException) as exc:
        await generate_near_duplicate_diff(uuid.uuid4(), db=db)
    assert exc.value.status_code == 404


def test_pack_and_unpack_summary_round_trip_and_legacy_text() -> None:
    packed = duplicate_compare.pack_summary("Two lines.", {"fp": "x", "method": "plain"})
    assert duplicate_compare.unpack_summary(packed) == (
        "Two lines.",
        {"fp": "x", "method": "plain"},
    )
    assert duplicate_compare.unpack_summary("Plain old text") == ("Plain old text", None)
    assert duplicate_compare.unpack_summary(None) == (None, None)


# ---------------------------------------------------------------- 7. system check
def _dup(profile: SystemProfile):
    return next(m for m in assess_modules(profile) if m.key == "duplicates")


def test_system_check_duplicates_text_follows_what_is_available() -> None:
    bare = _dup(BARE)
    assert bare.level == "reduced"
    assert "Similar text: by shared words" in bare.now
    assert "plain summary (no AI)" in bare.now
    assert "Similar photos: missing" in bare.now
    assert "list-only" in bare.now

    full = _dup(
        replace(
            BARE,
            packages=frozenset({"sentence_transformers", "imagehash"}),
            big_search_ready=True,
            cloud_keys=frozenset({"claude"}),
        )
    )
    assert full.level == "full"
    assert "by meaning" in full.now and "Claude Haiku" in full.now
    assert "Similar photos: yes" in full.now

    local_only = _dup(
        replace(
            BARE,
            packages=frozenset({"sentence_transformers", "imagehash"}),
            big_search_ready=True,
            ollama_running=True,
            ollama_model_ready=True,
        )
    )
    assert local_only.level == "full" and "local AI, then a plain summary" in local_only.now
    assert system_check is not None
