from pathlib import Path

from app.services.executor import _verified_move
from app.services.hashing import compute_fast_hash, compute_sha256, should_ignore


def test_fast_hash_and_sha256_match_identical_files(tmp_path: Path) -> None:
    content = b"solid-engine-test-payload-" * 5000  # > 128KB to test head+tail chunking
    f1 = tmp_path / "original.bin"
    f2 = tmp_path / "copy.bin"
    f3 = tmp_path / "different.bin"

    f1.write_bytes(content)
    f2.write_bytes(content)
    f3.write_bytes(content + b"x")

    assert compute_fast_hash(f1) == compute_fast_hash(f2)
    assert compute_sha256(f1) == compute_sha256(f2)
    assert compute_fast_hash(f1) != compute_fast_hash(f3)


def test_should_ignore_filters_temp_and_quarantine(tmp_path: Path) -> None:
    globs = [".git", "node_modules", ".solid_quarantine", "*.tmp", "*.crdownload"]
    assert should_ignore(tmp_path / ".solid_quarantine" / "2026-12-11" / "a.pdf", tmp_path, globs)
    assert should_ignore(tmp_path / "repo" / "node_modules" / "pkg" / "index.js", tmp_path, globs)
    assert should_ignore(tmp_path / "download.crdownload", tmp_path, globs)
    assert not should_ignore(tmp_path / "docs" / "proposal.pdf", tmp_path, globs)


def test_verified_move_preserves_sha256(tmp_path: Path) -> None:
    src = tmp_path / "inbox" / "report.txt"
    src.parent.mkdir(parents=True)
    src.write_text("important project data", encoding="utf-8")

    dest = tmp_path / ".solid_quarantine" / "2026-12-11" / "report.txt"
    sha_before, sha_after = _verified_move(src, dest)

    assert sha_before == sha_after
    assert not src.exists()
    assert dest.exists()
    assert dest.read_text(encoding="utf-8") == "important project data"
