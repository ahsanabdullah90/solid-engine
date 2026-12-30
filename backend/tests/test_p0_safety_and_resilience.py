from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from read_state import READ_CLEAN

from app.db.ids import parse_uuid_safe
from app.db.models import (
    Asset,
    AssetStatus,
    AuditLog,
    Project,
)
from app.modules.duplicates.compare import check_cloud_diff_privacy
from app.modules.duplicates.routes import generate_near_duplicate_diff
from app.modules.sorting import nodes
from app.modules.sorting.nodes import apply_or_propose_node
from app.services.approvals import is_allowed_move_folder
from app.services.executor import SafeExecutionError, SafeExecutor
from app.services.hashing import compute_sha256
from app.services.incidents import (
    CircuitBreaker,
    CircuitOpenError,
    append_crash_log_entry,
    format_bug_report_markdown,
    redact_sensitive_text,
)
from app.watcher.daemon import FailureCooldownTracker

# ---------------------------------------------------------------------------
# P0-1: Verify SHA-256 BEFORE moving in SafeExecutor.rollback_audit_log
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rollback_aborts_before_moving_modified_file(tmp_path: Path) -> None:
    original_src = tmp_path / "inbox" / "contract.pdf"
    quarantine_dest = tmp_path / ".solid_quarantine" / "contract.pdf"
    quarantine_dest.parent.mkdir(parents=True, exist_ok=True)
    quarantine_dest.write_bytes(b"original bytes")
    recorded_after_sha = compute_sha256(quarantine_dest)

    # Simulate external modification after the quarantine move
    quarantine_dest.write_bytes(b"tampered bytes after move")

    audit_id = uuid.uuid4()
    entry = SimpleNamespace(
        id=audit_id,
        proposal_id=None,
        reversible=True,
        reverted_at=None,
        source_path=str(original_src),
        dest_path=str(quarantine_dest),
        sha256_after=recorded_after_sha,
        details={"asset_id": str(uuid.uuid4()), "previous_status": AssetStatus.INDEXED.value},
        full_path=str(quarantine_dest),  # db.get answers with this for the file's record too
    )

    db = AsyncMock()
    db.get = AsyncMock(return_value=entry)

    with pytest.raises(SafeExecutionError, match="File changed"):
        await SafeExecutor.rollback_audit_log(db, audit_id)

    # Critical assertion: file must NOT have been moved back to original_src
    assert quarantine_dest.exists()
    assert not original_src.exists()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_rollback_succeeds_when_sha_matches(tmp_path: Path) -> None:
    original_src = tmp_path / "inbox" / "report.txt"
    quarantine_dest = tmp_path / ".solid_quarantine" / "report.txt"
    quarantine_dest.parent.mkdir(parents=True, exist_ok=True)
    quarantine_dest.write_text("clean content", encoding="utf-8")
    recorded_sha = compute_sha256(quarantine_dest)

    asset_id = uuid.uuid4()
    asset = SimpleNamespace(
        id=asset_id,
        full_path=str(quarantine_dest),
        filename="report.txt",
        ext=".txt",
        status=AssetStatus.QUARANTINED,
    )
    audit_id = uuid.uuid4()
    entry = SimpleNamespace(
        id=audit_id,
        proposal_id=None,
        reversible=True,
        reverted_at=None,
        source_path=str(original_src),
        dest_path=str(quarantine_dest),
        sha256_after=recorded_sha,
        details={"asset_id": str(asset_id), "previous_status": AssetStatus.INDEXED.value},
    )

    async def fake_get(model, obj_id):
        if model is AuditLog:
            return entry
        if model is Asset:
            return asset
        return None

    db = AsyncMock()
    db.get = AsyncMock(side_effect=fake_get)
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    rollback_log = await SafeExecutor.rollback_audit_log(db, audit_id)

    assert original_src.exists()
    assert not quarantine_dest.exists()
    assert asset.full_path == str(original_src)
    assert asset.status == AssetStatus.INDEXED
    assert entry.reverted_at is not None
    assert rollback_log.action_type == "ROLLBACK"


# ---------------------------------------------------------------------------
# P0-2: Privacy Gate on POST /api/duplicates/{group_id}/diff
# ---------------------------------------------------------------------------


def test_check_cloud_diff_privacy_flags_local_only_and_pii() -> None:
    normal_asset = SimpleNamespace(
        full_path="/data/notes.md",
        filename="notes.md",
        ext=".md",
        extracted_text_preview="Project roadmap and sprint milestones.",
        **READ_CLEAN,
    )
    normal_root = SimpleNamespace(local_only=False)
    assert check_cloud_diff_privacy([(normal_asset, normal_root)]) == []

    local_root = SimpleNamespace(local_only=True)
    assert len(check_cloud_diff_privacy([(normal_asset, local_root)])) == 1

    pii_asset = SimpleNamespace(
        full_path="/data/personal/tax_return_2025.pdf",
        filename="tax_return_2025.pdf",
        ext=".pdf",
        extracted_text_preview="Adjusted gross income...",
        **READ_CLEAN,
    )
    assert len(check_cloud_diff_privacy([(pii_asset, normal_root)])) == 1


@pytest.mark.asyncio
async def test_generate_near_duplicate_diff_local_only_never_calls_claude() -> None:
    root_id = uuid.uuid4()
    asset_a_id = uuid.uuid4()
    asset_b_id = uuid.uuid4()
    group_id = uuid.uuid4()

    group = SimpleNamespace(
        id=group_id,
        canonical_asset_id=asset_a_id,
        diff_summary=None,
        members=[
            SimpleNamespace(asset_id=asset_a_id),
            SimpleNamespace(asset_id=asset_b_id),
        ],
    )
    now = datetime.now(UTC)

    def make(asset_id: uuid.UUID, name: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=asset_id,
            root_id=root_id,
            filename=name,
            ext=".txt",
            full_path=f"/vault/{name}",
            extracted_text_preview="safe preview",
            file_modified_at=now,
            size_bytes=10,
            sha256=name,
        )

    root = SimpleNamespace(id=root_id, local_only=True)
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=group)
    db.scalars = AsyncMock(
        side_effect=[
            SimpleNamespace(
                all=lambda: [make(asset_a_id, "doc_a.txt"), make(asset_b_id, "doc_b.txt")]
            ),
            [root],
        ]
    )

    with (
        patch("app.modules.duplicates.compare.settings.anthropic_api_key", "sk-ant-test-key"),
        patch(
            "app.modules.duplicates.compare.compare_near_duplicates_with_claude",
            AsyncMock(),
        ) as mock_claude,
        patch(
            "app.modules.duplicates.compare._compare_with_local_ai", AsyncMock(return_value=None)
        ),
    ):
        result = await generate_near_duplicate_diff(group_id, db=db)

    assert result["method"] == "plain"
    assert result["private"] is True
    mock_claude.assert_not_awaited()


# ---------------------------------------------------------------------------
# P0-3: Validate LLM target_id & suggested_move_folder in apply_or_propose_node
# ---------------------------------------------------------------------------


def test_parse_uuid_safe_and_allowed_move_folder(tmp_path: Path) -> None:
    uid = uuid.uuid4()
    assert parse_uuid_safe(str(uid)) == uid
    assert parse_uuid_safe("not-a-uuid") is None
    assert parse_uuid_safe(None) is None

    watched = tmp_path / "Projects"
    inside = watched / "Alpha" / "docs"
    outside = tmp_path / "Windows" / "System32"
    traversal = str(watched / ".." / "OutsideSecret")

    assert is_allowed_move_folder(str(inside), [str(watched)]) == inside.resolve()
    assert is_allowed_move_folder(str(watched), [str(watched)]) == watched.resolve()
    assert is_allowed_move_folder(str(outside), [str(watched)]) is None
    assert is_allowed_move_folder(traversal, [str(watched)]) is None
    assert is_allowed_move_folder(None, [str(watched)]) is None


@pytest.mark.asyncio
async def test_apply_or_propose_parks_in_inbox_on_malformed_or_missing_target_id() -> None:
    asset_id = uuid.uuid4()
    asset = SimpleNamespace(
        id=asset_id,
        full_path="/data/note.txt",
        filename="note.txt",
        summary=None,
        tags=[],
        status=AssetStatus.INDEXED,
    )

    class FakeSessionCM:
        def __init__(self, session) -> None:
            self._session = session

        async def __aenter__(self):
            return self._session

        async def __aexit__(self, exc_type, exc, tb):
            return False

    # Case 1: malformed UUID from LLM
    db_bad_uuid = AsyncMock()
    db_bad_uuid.get = AsyncMock(return_value=asset)
    db_bad_uuid.commit = AsyncMock()

    with patch.object(nodes, "AsyncSessionLocal", return_value=FakeSessionCM(db_bad_uuid)):
        out = await apply_or_propose_node(
            {
                "asset_id": str(asset_id),
                "classification_source": "DEEPSEEK",
                "classification": {
                    "confidence": 0.96,
                    "target_type": "PROJECT",
                    "target_id": "hallucinated-project-id",
                    "summary": "Notes",
                    "tags": ["notes"],
                },
            }
        )

    assert out["final_status"] == "INBOX"
    assert asset.status == AssetStatus.INBOX

    # Case 2: syntactically valid UUID that does not exist in Project table
    asset.status = AssetStatus.INDEXED
    missing_target = uuid.uuid4()

    async def fake_get(model, obj_id):
        if model is Asset:
            return asset
        if model is Project:
            return None
        return None

    db_missing_row = AsyncMock()
    db_missing_row.get = AsyncMock(side_effect=fake_get)
    db_missing_row.commit = AsyncMock()

    with patch.object(nodes, "AsyncSessionLocal", return_value=FakeSessionCM(db_missing_row)):
        out2 = await apply_or_propose_node(
            {
                "asset_id": str(asset_id),
                "classification_source": "DEEPSEEK",
                "classification": {
                    "confidence": 0.96,
                    "target_type": "PROJECT",
                    "target_id": str(missing_target),
                },
            }
        )

    assert out2["final_status"] == "INBOX"
    assert asset.status == AssetStatus.INBOX


# ---------------------------------------------------------------------------
# P0-4: Redaction, Offline Crash JSONL Rotation, Circuit Breaker & Cooldown
# ---------------------------------------------------------------------------


def test_redact_sensitive_text_strips_keys_urls_and_pii() -> None:
    raw = (
        "Error calling https://api.example.com with Authorization: Bearer secret.jwt.token "
        "sk-ant-api03-ABCDEF1234567890 sk-deepseek1234567890abcd "
        "postgresql+asyncpg://solid_user:SuperSecretPass@localhost:5432/solid_engine "
        "SSN 123-45-6789"
    )
    redacted = redact_sensitive_text(raw)
    assert "sk-ant-" not in redacted
    assert "sk-deepseek" not in redacted
    assert "secret.jwt.token" not in redacted
    assert "SuperSecretPass" not in redacted
    assert "123-45-6789" not in redacted
    assert "[REDACTED_API_KEY]" in redacted
    assert "[REDACTED_SSN]" in redacted


def test_append_crash_log_entry_writes_and_rotates(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "crash_report.jsonl"
    append_crash_log_entry({"id": "1", "msg": "first"}, log_path=log_file, max_bytes=20)
    assert log_file.exists()

    # First entry (~28 bytes) exceeds max_bytes=20, so second write rotates to .jsonl.1
    append_crash_log_entry(
        {"id": "2", "msg": "second entry triggers rotation"}, log_path=log_file, max_bytes=20
    )
    backup = log_file.with_suffix(".jsonl.1")
    assert backup.exists()
    latest = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert latest["id"] == "2"


def test_circuit_breaker_opens_and_recovers() -> None:
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=10.0)
    assert not cb.is_open("deepseek")
    assert cb.record_failure("deepseek") is False
    assert cb.record_failure("deepseek") is False
    assert cb.record_failure("deepseek") is True
    assert cb.is_open("deepseek")
    with pytest.raises(CircuitOpenError):
        cb.check("deepseek")

    cb.reset("deepseek")
    assert not cb.is_open("deepseek")


def test_watcher_failure_cooldown_suppresses_loop() -> None:
    tracker = FailureCooldownTracker(max_failures=3, cooldown_seconds=300.0)
    path = "/data/bad_file.pdf"
    assert tracker.record_failure(path, now=10.0) is False
    assert tracker.record_failure(path, now=11.0) is False
    assert tracker.record_failure(path, now=12.0) is True
    assert tracker.is_in_cooldown(path, now=100.0) is True
    assert tracker.is_in_cooldown(path, now=400.0) is False


def test_format_bug_report_markdown_redacts_secrets() -> None:
    md = format_bug_report_markdown(
        {
            "id": "inc-123",
            "created_at": "2026-12-11T12:00:00Z",
            "service": "worker",
            "severity": "ERROR",
            "error_code": "ARQ_MAX_RETRIES",
            "message": "Failed with key sk-ant-secret99999999",
            "traceback": "postgresql+asyncpg://solid_user:pw123@localhost/db",
            "context": {"asset_id": "asset-1"},
            "retry_count": 3,
        },
        health={"db": "ok", "redis": "ok"},
    )
    assert "### Solid Engine Bug Report" in md
    assert "ARQ_MAX_RETRIES" in md
    assert "sk-ant-secret" not in md
    assert "pw123" not in md
    assert "[REDACTED_API_KEY]" in md


def test_default_crash_log_isolated_in_pytest(tmp_path: Path) -> None:
    from app.services import incidents

    assert incidents.DEFAULT_CRASH_LOG_PATH.parent == tmp_path
    assert ".solid_cache" not in incidents.DEFAULT_CRASH_LOG_PATH.parts
