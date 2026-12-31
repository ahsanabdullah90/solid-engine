from pathlib import Path

from app.services.extractors import extract_content_cpu


def test_extract_plain_text_and_markdown(tmp_path: Path) -> None:
    md = tmp_path / "project_notes.md"
    md.write_text("# Architecture\nZero-loss local data guardian.", encoding="utf-8")

    result = extract_content_cpu(md, asset_id="test-1", thumbnail_cache_dir=tmp_path / "thumbs")
    assert "Zero-loss" in result.text
    assert not result.needs_ocr
    assert not result.needs_transcription
