"""Phase 6H: what the app reads from each made-up file today.

The set is in `reading_set/samples.py`. `KNOWN_MISSED` is what today's reader does not get.
It only shrinks: a listed part that is now read fails its test until it is taken off.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from reading_set import build
from reading_set.samples import HARD_FILES, SAMPLES, Sample

from app.services.extractors import extract_content_cpu

KNOWN_MISSED: set[str] = {
    "long-text-end",
    "word-header",
    "word-footer",
    "word-comment",
    "word-footnote",
    "word-textbox",
    "word-alt",
    "excel-cell",
    "excel-long-number",
    "excel-sheet-name",
    "excel-hidden-sheet",
    "excel-comment",
    "excel-header",
    "slides-title",
    "slides-body",
    "slides-notes",
    "slides-comment",
    "mail-subject",
    "mail-body",
    "mail-attachment-name",
    "zip-name",
}

EXPECTED = [(sample, part) for sample in SAMPLES for part in sample.expect]


def _read(path: Path, cache: Path):
    return extract_content_cpu(path, asset_id="reading-set", thumbnail_cache_dir=cache)


@pytest.mark.parametrize(("sample", "part"), EXPECTED, ids=[f"{s.id}-{p}" for s, p in EXPECTED])
def test_part_is_read(sample: Sample, part: str, tmp_path: Path) -> None:
    path = tmp_path / sample.name
    sample.make(path)
    result = _read(path, tmp_path)
    seen = "\n".join([result.text, *(c.content for c in result.chunks)])
    found = sample.expect[part] in seen
    case = f"{sample.id}-{part}"
    if case in KNOWN_MISSED:
        assert not found, f"{case} is read now: take it off the known list"
    else:
        assert found, f"{case}: the words were not read"


@pytest.mark.parametrize(("case", "name", "make"), HARD_FILES, ids=[c for c, _, _ in HARD_FILES])
def test_hard_file_is_survived(
    case: str, name: str, make: Callable[[Path], None], tmp_path: Path
) -> None:
    path = tmp_path / name
    make(path)
    started = time.monotonic()
    _read(path, tmp_path)
    assert time.monotonic() - started < 30


@pytest.mark.parametrize("pages", [[None], ["a covering letter with words " * 3, None]])
def test_scanned_pages_ask_for_ocr(pages: list[str | None], tmp_path: Path) -> None:
    path = tmp_path / "scan.pdf"
    build.pdf(path, pages)
    wanted = _read(path, tmp_path).needs_ocr
    if len(pages) > 1:
        assert not wanted, "a scanned page among text pages is read now: update this test"
    else:
        assert wanted


def test_the_known_list_names_real_cases() -> None:
    assert KNOWN_MISSED <= {f"{sample.id}-{part}" for sample, part in EXPECTED}
