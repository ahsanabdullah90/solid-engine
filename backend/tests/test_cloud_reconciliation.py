"""Tests for the Cloud Reconciliation & Safe Offload Connector drop-in module.

Verifies:
1. Single-pass MD5 + SHA-256 hashing.
2. All 5 reconciliation states (SYNCED_VERIFIED, NEEDS_UPLOAD, NEEDS_CLOUD_UPDATE,
   CONFLICT, REMOTE_ONLY).
3. Pre-offload safety gate blocks removal on live hash mismatch (TOCTOU protection).
4. Pre-offload safety gate moves verified files to `.solid_quarantine/cloud_offload/`
   without hard-deleting.
5. `rclone lsjson --hash` JSON parsing.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.modules.cloud_storage.cloud_reconciliation import (
    LocalFileEntry,
    OffloadSafetyError,
    RemoteFileEntry,
    check_offload,
    compute_local_hashes,
    move_offloaded,
    reconcile_inventory,
)
from app.services.rclone import parse_rclone_lsjson


def _offload_steps(local_path, root_path, expected_remote_md5, expected_remote_sha256):
    """The two steps the Offload button takes: check, then move."""
    plan = check_offload(local_path, root_path, expected_remote_md5, expected_remote_sha256)
    move_offloaded(plan)
    return plan


def test_reconcile_all_five_states() -> None:
    t_old = datetime(2026, 1, 1, tzinfo=UTC)
    t_new = t_old + timedelta(days=2)

    locals_list = [
        # 1. Exact hash match even with different filename in cloud
        LocalFileEntry(
            "a1",
            "/data/report.pdf",
            "proj/report.pdf",
            "report.pdf",
            100,
            "md5_same",
            "sha_same",
            t_old,
        ),
        # 2. Local only -> NEEDS_UPLOAD
        LocalFileEntry(
            "a2", "/data/new.docx", "proj/new.docx", "new.docx", 200, "md5_only_local", None, t_new
        ),
        # 3. Same path, local newer -> NEEDS_CLOUD_UPDATE
        LocalFileEntry(
            "a3", "/data/spec.md", "proj/spec.md", "spec.md", 300, "md5_local_v2", None, t_new
        ),
        # 4. Same path, remote newer -> CONFLICT
        LocalFileEntry(
            "a4", "/data/notes.md", "proj/notes.md", "notes.md", 400, "md5_local_old", None, t_old
        ),
    ]

    remotes_list = [
        RemoteFileEntry(
            "r1",
            "archive/report_renamed.pdf",
            "report_renamed.pdf",
            100,
            "md5_same",
            "sha_same",
            t_old,
        ),
        RemoteFileEntry("r2", "proj/spec.md", "spec.md", 250, "md5_cloud_v1", None, t_old),
        RemoteFileEntry("r3", "proj/notes.md", "notes.md", 420, "md5_cloud_newer", None, t_new),
        RemoteFileEntry(
            "r4", "cloud_only/invoice.pdf", "invoice.pdf", 500, "md5_remote_only", None, t_new
        ),
    ]

    uploaded = frozenset({("a3", "proj/spec.md", "md5_cloud_v1")})
    results = reconcile_inventory(locals_list, remotes_list, uploaded)
    by_name = {r.filename: r for r in results}

    assert by_name["report.pdf"].state == "SYNCED_VERIFIED"
    assert by_name["report.pdf"].safe_to_offload is True

    assert by_name["new.docx"].state == "NEEDS_UPLOAD"
    assert by_name["new.docx"].safe_to_offload is False

    assert by_name["spec.md"].state == "NEEDS_CLOUD_UPDATE"
    assert by_name["spec.md"].safe_to_offload is False

    assert by_name["notes.md"].state == "CONFLICT"
    assert by_name["notes.md"].safe_to_offload is False

    assert by_name["invoice.pdf"].state == "REMOTE_ONLY"
    assert by_name["invoice.pdf"].safe_to_offload is False


def test_safe_offload_blocks_if_file_modified_after_scan(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    root.mkdir()
    f = root / "video.mp4"
    f.write_bytes(b"original content synced to drive")
    old_md5, old_sha = compute_local_hashes(f)

    # Simulate user editing the file after reconciliation
    f.write_bytes(b"edited content NOT on drive yet")

    with pytest.raises(OffloadSafetyError, match="BLOCKED"):
        _offload_steps(
            local_path=f,
            root_path=root,
            expected_remote_md5=old_md5,
            expected_remote_sha256=old_sha,
        )
    # File must remain untouched on physical drive
    assert f.is_file()


def test_safe_offload_moves_verified_file_to_quarantine(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    root.mkdir()
    f = root / "archive.zip"
    f.write_bytes(b"exact synced archive payload")
    md5_hex, sha_hex = compute_local_hashes(f)

    res = _offload_steps(
        local_path=f,
        root_path=root,
        expected_remote_md5=md5_hex,
        expected_remote_sha256=sha_hex,
    )
    assert res["offloaded"] is True
    assert not f.exists()
    q_path = Path(res["quarantine_path"])
    assert q_path.is_file()
    assert q_path.read_bytes() == b"exact synced archive payload"


def test_parse_rclone_lsjson() -> None:
    sample = json.dumps(
        [
            {"Path": "sub", "Name": "sub", "IsDir": True, "Size": -1},
            {
                "Path": "sub/budget.xlsx",
                "Name": "budget.xlsx",
                "IsDir": False,
                "Size": 4096,
                "ID": "1abcXYZ",
                "ModTime": "2026-12-01T10:00:00Z",
                "Hashes": {"md5": "AABBCC11223344556677889900AABBCC"},
            },
        ]
    )
    parsed = parse_rclone_lsjson(sample, base_prefix="Projects")
    assert len(parsed) == 1
    assert parsed[0]["remote_path"] == "Projects/sub/budget.xlsx"
    assert parsed[0]["md5_checksum"] == "aabbcc11223344556677889900aabbcc"
