"""Another computer's backup is listed and opened with its recovery key, and only read."""

from __future__ import annotations

import hashlib
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.modules.backups import other_computer
from app.modules.backups.runner import (
    RESTIC_REPO_NAME,
    RESTIC_SECRET,
    generate_recovery_key,
    restic_is_set_up,
)
from app.services import restic, secret_store
from app.services.hashing import compute_sha256

real_restic = pytest.mark.skipif(not restic.available(), reason="needs restic")


@pytest.fixture(autouse=True)
def _own_places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secret_store, "SECRETS_DIR", tmp_path / "secrets")
    monkeypatch.setattr(other_computer, "data_root", lambda: tmp_path / "data")
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))


def _dump(folder: Path, name: str, content: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dump = folder / name
    dump.write_bytes(content)
    dump.with_suffix(".dump.sha256").write_text(f"{compute_sha256(dump)}  {name}\n", "utf-8")
    return dump


def _tree(place: Path) -> dict[str, str]:
    return {
        str(p.relative_to(place)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
        for p in sorted(place.rglob("*"))
    }


def _repository(place: Path, staging: Path, key: str) -> str:
    """A real repository in the other computer's folder, holding one database copy."""
    repo = place / "old-pc-0a1b2c" / RESTIC_REPO_NAME
    _dump(staging / "db_snapshots", "solid_engine_2.dump", b"newer")
    _dump(staging / "my [files]", "solid_engine_9.dump", b"the person's own file")
    env = {**os.environ, "RESTIC_PASSWORD": key}
    for args in (["init"], ["backup", str(staging)]):
        subprocess.run(["restic", "-r", str(repo), *args], check=True, env=env, capture_output=True)
    return str(repo)


def test_the_place_is_listed_by_computer_without_reading_the_copies(tmp_path: Path) -> None:
    place = tmp_path / "place"
    old = place / "old-pc-0a1b2c" / "db_snapshots"
    _dump(old, "solid_engine_1.dump", b"one")
    _dump(old, "solid_engine_2.unverified.dump", b"not proven")
    (old / "solid_engine_3.dump").write_bytes(b"no checksum")
    (place / "holiday").mkdir()
    before = _tree(place)

    found = other_computer.find_backups(place).backups

    assert [(b.folder, b.computer, [c.name for c in b.copies]) for b in found] == [
        ("old-pc-0a1b2c", "old-pc", ["solid_engine_1.dump"])
    ]
    assert found[0].repository is None and _tree(place) == before


@real_restic
def test_the_key_opens_the_backup_and_nothing_is_written_into_it(tmp_path: Path) -> None:
    place, key = tmp_path / "place", generate_recovery_key()
    repo = _repository(place, tmp_path / "old computer", key)
    before = _tree(place)

    assert other_computer.find_backups(place).backups[0].repository == repo
    copies = other_computer.open_backup(repo, f"  {key.lower()} ")
    fetched = other_computer.fetch_copy(repo, key, copies[0])

    assert [c.name for c in copies] == ["solid_engine_2.dump"]  # not the person's own file
    assert (
        fetched.read_bytes() == b"newer"
        and fetched.parent == tmp_path / "data" / "from-other-computer"
    )
    assert fetched.with_suffix(".dump.sha256").read_text("utf-8").split()[0] == compute_sha256(
        fetched
    )
    assert sorted(p.name for p in fetched.parent.iterdir()) == [
        "solid_engine_2.dump",
        "solid_engine_2.dump.sha256",
    ]
    assert secret_store.read_secret(other_computer.OTHER_KEY_SECRET) == key
    assert not secret_store.has_secret(RESTIC_SECRET) and not restic_is_set_up()
    assert _tree(place) == before


@real_restic
def test_a_wrong_key_is_refused_and_not_kept(tmp_path: Path) -> None:
    repo = _repository(tmp_path / "place", tmp_path / "old computer", generate_recovery_key())
    wrong = generate_recovery_key()

    with pytest.raises(other_computer.OtherBackupError, match="does not open") as refused:
        other_computer.open_backup(repo, wrong)

    assert wrong not in str(refused.value)
    assert not secret_store.has_secret(RESTIC_SECRET)
    assert not secret_store.has_secret(other_computer.OTHER_KEY_SECRET)


@real_restic
def test_a_key_this_computer_already_has_is_not_replaced(tmp_path: Path) -> None:
    key = generate_recovery_key()
    repo = _repository(tmp_path / "place", tmp_path / "old computer", key)
    secret_store.store_secret(RESTIC_SECRET, "this computer's own")

    other_computer.open_backup(repo, key)

    assert secret_store.read_secret(RESTIC_SECRET) == "this computer's own"
    assert secret_store.read_secret(other_computer.OTHER_KEY_SECRET) == key


def test_one_folder_that_may_not_be_opened_does_not_end_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = tmp_path / "place"
    (place / "System Volume Information").mkdir(parents=True)
    _dump(place / "old-pc-0a1b2c" / "db_snapshots", "solid_engine_1.dump", b"one")
    real = Path.is_file

    def denied(path: Path) -> bool:
        if "System Volume Information" in path.parts:
            raise PermissionError(13, "Access is denied")
        return real(path)

    monkeypatch.setattr(Path, "is_file", denied)

    listing = other_computer.find_backups(place)

    assert [b.folder for b in listing.backups] == ["old-pc-0a1b2c"] and listing.unreadable == 1
    with pytest.raises(other_computer.OtherBackupError, match="could not be read"):
        other_computer.find_backups(tmp_path / "not there")


def test_a_copy_larger_than_the_free_space_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("restic must not run")

    monkeypatch.setattr(restic, "restore_files", never)
    huge = other_computer.Copy("solid_engine_1.dump", datetime.now(UTC), "/x/y", 10**18, "s")

    with pytest.raises(other_computer.OtherBackupError, match="Not enough free space"):
        other_computer.fetch_copy("repo", "key", huge)


@pytest.mark.parametrize(
    ("code", "said", "words"),
    [
        (12, "", "does not open"),
        (1, "Fatal: wrong password or no key found", "does not open"),
        (10, "", "no encrypted backup"),
        (1, "disk trouble", "could not be read: disk trouble"),
    ],
)
def test_what_restic_refuses_is_said_in_words_and_the_key_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, code: int, said: str, words: str
) -> None:
    seen: dict[str, str] = {}

    def find(repo: str, pattern: str, *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        seen.update(env)
        return subprocess.CompletedProcess([], code, "", said)

    monkeypatch.setattr(restic, "available", lambda: True)
    monkeypatch.setattr(restic, "find", find)
    dropped = ("RESTIC_PASSWORD_FILE", "RESTIC_PASSWORD_COMMAND", "RESTIC_REPOSITORY_FILE")
    for name in dropped:
        monkeypatch.setenv(name, "somewhere")

    with pytest.raises(other_computer.OtherBackupError, match=words):
        other_computer.open_backup("repo", "typed")

    assert seen["RESTIC_PASSWORD"] == "typed" and not set(dropped) & set(seen)
    assert not secret_store.has_secret(RESTIC_SECRET)
