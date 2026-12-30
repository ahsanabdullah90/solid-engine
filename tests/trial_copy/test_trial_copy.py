"""Tests for the trial-copy tool: originals untouched, copies verified, no overwrites."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tools.trial_copy import __main__ as cli
from tools.trial_copy.core import (
    TrialCopyError,
    check_folders,
    copy_verified,
    make_plan,
    run_copy,
)


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def source(tmp_path: Path) -> Path:
    src = tmp_path / "real"
    _write(src / "letters" / "a.pdf", b"pdf-a")
    _write(src / "letters" / "b.docx", b"docx-b")
    _write(src / "photos" / "c.jpg", b"jpg-c")
    _write(src / "audio" / "d.mp3", b"mp3-d")
    _write(src / "misc" / "e.bin", b"bin-e")
    _write(src / "empty.txt", b"")
    _write(src / ".git" / "config", b"hidden")
    _write(src / "node_modules" / "x.js", b"skip")
    return src


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (0, "0 bytes"),
        (1, "1 byte"),
        (512, "512 bytes"),
        (1023, "1023 bytes"),
        (1024, "1.0 KB"),
        (1536, "1.5 KB"),
        (1024 * 1024 - 1, "1.0 MB"),
        (1024 * 1024, "1.0 MB"),
        (1024 * 1024 * 1024 - 1, "1.0 GB"),
        (1024 * 1024 * 1024, "1.0 GB"),
        (5 * 1024 * 1024 * 1024, "5.0 GB"),
    ],
)
def test_human_formats_sizes_with_best_unit(size: int, expected: str) -> None:
    assert cli._human(size) == expected


def test_refuses_trial_folder_inside_source(source: Path) -> None:
    with pytest.raises(TrialCopyError):
        check_folders(source, source / "trial")
    with pytest.raises(TrialCopyError):
        check_folders(source, source)


def test_refuses_source_inside_trial_folder(source: Path) -> None:
    with pytest.raises(TrialCopyError):
        check_folders(source, source.parent)


def test_plan_spreads_kinds_and_skips_hidden_and_empty(source: Path) -> None:
    plan = make_plan(
        source,
        max_files=100,
        max_bytes=10_000,
        max_file_bytes=10_000,
        duplicates=0,
        seed=1,
    )
    names = {p.name for p in plan.picked}
    assert names == {"a.pdf", "b.docx", "c.jpg", "d.mp3", "e.bin"}
    assert plan.counts == {"documents": 2, "images": 1, "audio": 1, "other": 1}


def test_plan_respects_file_limit_round_robin(source: Path) -> None:
    plan = make_plan(
        source,
        max_files=3,
        max_bytes=10_000,
        max_file_bytes=10_000,
        duplicates=0,
        seed=1,
    )
    assert len(plan.picked) == 3
    # Round robin: three different kinds before any kind gets a second file.
    assert len(plan.counts) == 3


def test_copy_never_overwrites(tmp_path: Path) -> None:
    src = _write(tmp_path / "s" / "f.txt", b"new")
    existing = _write(tmp_path / "d" / "f.txt", b"old")
    final, digest = copy_verified(src, existing)
    assert final.name == "f_1.txt"
    assert existing.read_bytes() == b"old"
    assert final.read_bytes() == b"new"
    assert digest == hashlib.sha256(b"new").hexdigest()


def test_run_copy_leaves_source_untouched_and_adds_duplicates(source: Path, tmp_path: Path) -> None:
    before = _snapshot(source)
    dest = tmp_path / "trial"
    plan = make_plan(
        source,
        max_files=100,
        max_bytes=10_000,
        max_file_bytes=10_000,
        duplicates=2,
        seed=1,
    )
    results = run_copy(source, dest, plan)
    assert _snapshot(source) == before
    assert len(results) == 7
    dup_copies = [r.copy for r in results if r.duplicate]
    assert len(dup_copies) == 2
    assert all("duplicate-check" in c.parts for c in dup_copies)
    assert not list(dest.rglob("*.trial_tmp"))


def test_cli_preview_copies_nothing(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dest = tmp_path / "trial"
    assert cli.main(["--from", str(source), "--to", str(dest)]) == 0
    assert not dest.exists()
    assert "only a preview" in capsys.readouterr().out


def test_cli_go_copies_and_writes_manifest(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path / "repo")
    dest = tmp_path / "trial"
    assert cli.main(["--from", str(source), "--to", str(dest), "--duplicates", "1", "--go"]) == 0
    manifests = list((tmp_path / "repo" / ".local" / "trial-runs").glob("*.csv"))
    assert len(manifests) == 1
    assert len(manifests[0].read_text(encoding="utf-8").splitlines()) == 1 + 6


def test_cli_refusal_returns_error(source: Path) -> None:
    assert cli.main(["--from", str(source), "--to", str(source / "inside")]) == 2
