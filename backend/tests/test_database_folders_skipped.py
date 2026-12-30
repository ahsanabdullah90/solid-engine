"""A database folder inside a watched folder (an old copy after a move) is never listed."""

from pathlib import Path

from app.services.hashing import in_database_folder
from app.watcher.reconciler import _walk_root_files


def _database(folder: Path) -> None:
    for name in ("base/1", "global"):
        (folder / name).mkdir(parents=True)
    (folder / "PG_VERSION").write_text("16")
    (folder / "base" / "1" / "PG_VERSION").write_text("16")
    (folder / "base" / "1" / "1259").write_bytes(b"x")


def test_a_scan_skips_a_database_folder_and_says_which(tmp_path):
    _database(tmp_path / "old copy" / "pgdata")
    (tmp_path / "old copy" / "note.txt").write_text("x")
    (tmp_path / "versions").mkdir()
    (tmp_path / "versions" / "PG_VERSION").write_text("alone, it is just a file")

    skipped: list[Path] = []
    found, _ = _walk_root_files(tmp_path, [], False, databases=skipped)

    assert sorted(path.relative_to(tmp_path).as_posix() for path, _ in found) == [
        "old copy/note.txt",
        "versions/PG_VERSION",
    ]
    assert skipped == [tmp_path / "old copy" / "pgdata"]


def test_the_watcher_leaves_its_files_alone_too(tmp_path):
    _database(tmp_path / "pgdata")
    assert in_database_folder(tmp_path / "pgdata" / "base" / "1" / "1259", tmp_path)
    assert in_database_folder(tmp_path / "pgdata" / "postmaster.pid", tmp_path / "pgdata")
    assert not in_database_folder(tmp_path / "letter.txt", tmp_path)
