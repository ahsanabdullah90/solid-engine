"""The release build's own checks. The build itself runs on the Windows runner."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github" / "scripts"))

import release_windows as release


def refusal(**changes: object) -> str | None:
    facts = {"tags": ["v2.1.0"], "version": "2.1.0", "on_main": True, "changed": ""}
    return release.tag_refusal(**{**facts, **changes})  # type: ignore[arg-type]


def test_only_the_tagged_commit_on_main_is_a_release() -> None:
    assert refusal() is None
    assert "tag v2.1.0" in (refusal(tags=["v2.0.0"]) or "")
    assert "not on main" in (refusal(on_main=False) or "")
    assert "changed" in (refusal(changed=" M backend/app/main.py") or "")


def test_every_file_that_is_not_the_same_is_named(tmp_path: Path) -> None:
    for name, content in (("a/x", "1"), ("a/y", "1"), ("a/z", "1"), ("b/x", "1"), ("b/y", "2")):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    (tmp_path / "b" / "new").write_text("1", encoding="utf-8")

    found = release.differences(
        release.file_list(tmp_path / "a"), release.file_list(tmp_path / "b")
    )

    assert found == [
        "only in the second build: new",
        "differs: y",
        "only in the first build: z",
    ]
