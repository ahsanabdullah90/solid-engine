from pathlib import Path

from app.services.asset_files import compute_unified_diff, is_within_root


def test_is_within_root_blocks_path_traversal(tmp_path: Path) -> None:
    root = tmp_path / "watched"
    outside = tmp_path / "secret.txt"
    inside = root / "docs" / "notes.md"
    inside.parent.mkdir(parents=True)
    inside.write_text("ok", encoding="utf-8")
    outside.write_text("nope", encoding="utf-8")

    assert is_within_root(inside, root)
    assert not is_within_root(outside, root)
    assert not is_within_root(root / ".." / "secret.txt", root)


def test_compute_unified_diff_counts_changes() -> None:
    diff = compute_unified_diff("line1\nline2\n", "line1\nline2-edited\nline3\n")
    assert diff["added_lines"] == 2
    assert diff["removed_lines"] == 1
    assert any(ln.startswith("+line3") for ln in diff["lines"])
