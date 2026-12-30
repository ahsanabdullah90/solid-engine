from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.modules.backups import runner as backup_runner
from app.modules.chat.rag import build_chunk_rag_context
from app.modules.system_check import cli_audits
from app.services import long_run
from app.services.extractors import (
    chunk_markdown_text,
    chunk_pdf_pages,
    extract_content_cpu,
)

# ---------------------------------------------------------------------------
# T4: Page- & Heading-Anchored RAG Chunks
# ---------------------------------------------------------------------------


def test_chunk_markdown_text_anchors_headings_and_extracts_md(tmp_path: Path) -> None:
    md_text = "# Overview\nSystem overview paragraph.\n\n## Warranty Terms\n" + (
        "The inverter carries a 5-year warranty. " * 40
    )
    chunks = chunk_markdown_text(md_text, max_chars=400, overlap=50)
    assert len(chunks) >= 2
    assert chunks[0].heading == "Overview"
    assert any(c.heading == "Warranty Terms" for c in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))

    md_file = tmp_path / "manual.md"
    md_file.write_text(md_text, encoding="utf-8")
    extraction = extract_content_cpu(md_file, asset_id="md-1")
    assert len(extraction.chunks) >= 2
    assert extraction.chunks[0].heading == "Overview"


def test_chunk_pdf_pages_and_chunk_rag_context() -> None:
    chunks = chunk_pdf_pages(
        [
            (1, "Executive Summary\nAll solar telemetry is local-first."),
            (14, "Warranty Schedule\nCoverage extends through Nov 2029."),
        ]
    )
    assert len(chunks) == 2
    assert chunks[0].page_number == 1
    assert chunks[0].heading == "Executive Summary"
    assert chunks[1].page_number == 14
    assert chunks[1].heading == "Warranty Schedule"

    asset = SimpleNamespace(
        id=uuid.uuid4(),
        filename="Inverter_Spec_v4.pdf",
        full_path="/projects/atlas/Inverter_Spec_v4.pdf",
    )
    chunk_row = SimpleNamespace(
        chunk_index=1,
        page_number=14,
        heading="Warranty Schedule",
        content="Coverage extends through Nov 2029.",
    )
    context, citations = build_chunk_rag_context([(chunk_row, asset)])
    assert "p.14" in context
    assert "§ Warranty Schedule" in context
    assert citations[0]["page_number"] == 14
    assert citations[0]["heading"] == "Warranty Schedule"
    assert citations[0]["chunk_index"] == 1


# ---------------------------------------------------------------------------
# T5: Optional restic Encrypted Snapshot Adapter
# ---------------------------------------------------------------------------


def test_restic_unavailable_guard_and_json_summary(tmp_path: Path) -> None:
    with patch("app.modules.backups.runner.shutil.which", return_value=None):
        tools = backup_runner.detect_backup_tools()
        assert tools["restic"] is False
        res_bak = backup_runner.run_restic_backup([tmp_path], repository="rclone:gdrive:restic")
        assert res_bak["status"] == "unavailable"
        assert res_bak["available"] is False
        res_chk = backup_runner.run_restic_check(repository="rclone:gdrive:restic")
        assert res_chk["status"] == "unavailable"

    sample_out = "\n".join(
        [
            json.dumps({"message_type": "status", "percent_done": 0.5}),
            json.dumps({"message_type": "summary", "files_new": 4, "snapshot_id": "abc12345"}),
        ]
    )
    summary = backup_runner.parse_restic_backup_json(sample_out)
    assert summary["snapshot_id"] == "abc12345"
    assert summary["files_new"] == 4


def test_restic_backup_and_check_invokes_cli_with_password_file(tmp_path: Path) -> None:
    proj = tmp_path / "Atlas"
    proj.mkdir()
    pw_file = tmp_path / "restic.pw"
    pw_file.write_text("dummy", encoding="utf-8")

    fake_proc = MagicMock(
        returncode=0,
        stdout=json.dumps({"message_type": "summary", "snapshot_id": "deadbeef"}),
        stderr="",
    )
    with (
        patch("app.modules.backups.runner.shutil.which", return_value="/usr/bin/restic"),
        patch("app.modules.backups.runner.subprocess.run", return_value=fake_proc) as mock_run,
        patch.object(long_run, "run", mock_run),
    ):
        bak = backup_runner.run_restic_backup(
            [proj], repository="local:/tmp/repo", password_file=str(pw_file)
        )
        assert bak["status"] == "ok"
        assert bak["summary"]["snapshot_id"] == "deadbeef"
        assert mock_run.call_args.kwargs["env"]["RESTIC_PASSWORD_FILE"] == str(pw_file)

        chk = backup_runner.run_restic_check(
            repository="local:/tmp/repo", password_file=str(pw_file), read_data_subset="5%"
        )
        assert chk["status"] == "ok"
        assert "--read-data-subset=5%" in mock_run.call_args.args[0]


# ---------------------------------------------------------------------------
# T6: Optional czkawka_cli Video-Similarity & Corrupt-File Audit
# ---------------------------------------------------------------------------


def test_czkawka_parsers_and_unavailable_guard(tmp_path: Path) -> None:
    with patch("app.modules.system_check.cli_audits.shutil.which", return_value=None):
        assert cli_audits.detect_cli_audit_tools()["czkawka_cli"] is False
        res = cli_audits.run_czkawka_audit([tmp_path], mode="broken_files")
        assert res["status"] == "unavailable"
        assert res["available"] is False
        assert res["findings"] == []

    vid_json = json.dumps(
        [
            [
                {"path": "/v/clip_a.mp4", "size": 1024},
                {"path": "/v/clip_b.mp4", "size": 980},
            ]
        ]
    )
    assert len(cli_audits.parse_czkawka_similar_videos(vid_json)) == 1

    broken_json = json.dumps([{"path": "/bad/corrupt.jpg", "size": 12, "error_string": "EOF"}])
    broken = cli_audits.parse_czkawka_broken_files(broken_json)
    assert broken[0]["path"] == "/bad/corrupt.jpg"
    assert broken[0]["error"] == "EOF"

    ext_json = json.dumps(
        [{"path": "/docs/image.txt", "current_extension": "txt", "proper_extensions_group": "png"}]
    )
    bad_ext = cli_audits.parse_czkawka_bad_extensions(ext_json)
    assert bad_ext[0]["proper_extensions"] == "png"


def test_run_czkawka_audit_executes_readonly_and_parses_json(tmp_path: Path) -> None:
    target_dir = tmp_path / "Media"
    target_dir.mkdir()

    def fake_run(cmd, **_kwargs):
        out_path = Path(cmd[cmd.index("-C") + 1])
        out_path.write_text(
            json.dumps(
                [{"path": str(target_dir / "broken.pdf"), "error_string": "Invalid header"}]
            ),
            encoding="utf-8",
        )
        return MagicMock(returncode=0, stdout="", stderr="")

    with (
        patch(
            "app.modules.system_check.cli_audits.shutil.which", return_value="/usr/bin/czkawka_cli"
        ),
        patch("app.modules.system_check.cli_audits.subprocess.run", side_effect=fake_run),
    ):
        res = cli_audits.run_czkawka_audit([target_dir], mode="broken_files")

    assert res["status"] == "ok"
    assert res["count"] == 1
    assert res["findings"][0]["error"] == "Invalid header"
