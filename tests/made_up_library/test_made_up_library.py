"""The made-up library is the same for the same seed, and writes only where it may."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from tools import made_up_library
from tools.made_up_library import Refused, build


def _listed(listing: Path) -> list[dict]:
    return json.loads(listing.read_text(encoding="utf-8"))["files"]


def test_the_same_seed_gives_the_same_files(tmp_path: Path) -> None:
    one = _listed(build(tmp_path / "one", 60, 7))
    two = _listed(build(tmp_path / "two", 60, 7))
    assert one == two
    assert one != _listed(build(tmp_path / "three", 60, 8))


def test_every_listed_file_is_there_with_its_hash_and_no_other(tmp_path: Path) -> None:
    folder = tmp_path / "made"
    entries = _listed(build(folder, 150, 1))
    assert len(entries) == 150
    on_disk = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
    assert on_disk == {e["path"] for e in entries}
    for entry in entries:
        assert hashlib.sha256((folder / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]


def test_the_share_of_each_kind(tmp_path: Path) -> None:
    entries = _listed(build(tmp_path / "made", 150, 1))
    urdu = sum(e["language"] == "ur" for e in entries)
    assert 0.16 <= urdu / len(entries) <= 0.26
    assert any(e["language"] == "both" for e in entries)
    assert {"letter", "invoice", "tender", "licence", "meeting notes", "list", "scan", "photo"} <= {
        e["kind"] for e in entries
    }
    by_path = {e["path"]: e for e in entries}
    copies = [e for e in entries if e["copy_of"]]
    assert len(copies) >= 3
    assert all(by_path[e["copy_of"]]["sha256"] == e["sha256"] for e in copies)
    assert any(e["version_of"] for e in entries)
    assert sum(e["private"] for e in entries) == 4


@pytest.mark.parametrize("what", ["not empty", "a file", "list there", "inside the project"])
def test_a_place_it_may_not_write_to_is_refused(tmp_path: Path, what: str) -> None:
    folder = tmp_path / "made"
    if what == "not empty":
        folder.mkdir()
        (folder / "mine.txt").write_text("keep", encoding="utf-8")
    elif what == "a file":
        folder.write_text("keep", encoding="utf-8")
    elif what == "list there":
        (tmp_path / "made.list.json").write_text("keep", encoding="utf-8")
    else:
        folder = made_up_library.PROJECT / "made-up-here"
    before = sorted(tmp_path.rglob("*"))

    with pytest.raises(Refused):
        build(folder, 60, 1)

    assert sorted(tmp_path.rglob("*")) == before
    assert not (made_up_library.PROJECT / "made-up-here").exists()


def test_too_few_or_too_many_files_are_refused(tmp_path: Path) -> None:
    for files in (made_up_library.FEWEST - 1, made_up_library.MOST + 1):
        with pytest.raises(Refused):
            build(tmp_path / "made", files)
    assert not (tmp_path / "made").exists()


def test_no_identity_or_account_number_stands_in_the_source() -> None:
    source = Path(made_up_library.__file__).read_text(encoding="utf-8")
    assert not re.search(r"\d{7,}", source.replace("0000000000 65535", ""))
