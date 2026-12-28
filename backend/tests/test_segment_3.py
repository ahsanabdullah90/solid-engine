import uuid
from pathlib import Path

from app.modules.duplicates.near import phash_hamming_distance
from app.services.extractors import extract_content_cpu
from app.services.text_search import reciprocal_rank_fusion


def test_extract_plain_text_and_markdown(tmp_path: Path) -> None:
    md = tmp_path / "project_notes.md"
    md.write_text("# Architecture\nZero-loss local data guardian.", encoding="utf-8")

    result = extract_content_cpu(md, asset_id="test-1", thumbnail_cache_dir=tmp_path / "thumbs")
    assert "Zero-loss" in result.text
    assert not result.needs_ocr
    assert not result.needs_transcription


def test_phash_hamming_distance() -> None:
    assert phash_hamming_distance("ffffffffffffffff", "ffffffffffffffff") == 0
    assert phash_hamming_distance("ffffffffffffffff", "fffffffffffffffe") == 1
    assert phash_hamming_distance("0000000000000000", "000000000000000f") == 4


def test_reciprocal_rank_fusion_boosts_items_in_both_lists() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fused = reciprocal_rank_fusion([[a, b], [b, c]])
    assert fused[0][0] == b
