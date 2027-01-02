"""A backup takes the sealed copy of a file, never the readable original that sealing set aside."""

import os
import shutil
import subprocess
from pathlib import Path, PurePath

import pytest

from app.modules.backups import earlier
from app.modules.backups.drill import _left_out
from app.modules.backups.runner import (
    mirror_project_folder,
    run_restic_backup,
    take_picture,
    verify_copy,
)
from app.modules.vault.personal_vault import seal_copy_on_disk
from app.services import long_run, restic

ORIGINAL = ".solid_quarantine/vault_originals/1_salary.txt"
NESTED = "inner/.solid_quarantine/vault_originals/2_salary.txt"
KEPT = (
    ".solid_vault/1.sldvlt",
    ".solid_quarantine/vault_replaced/3_salary.txt",
    ".solid_quarantine/2027-01-02/4_old.txt",
    "vault_originals/a folder of the owner.txt",
    "letters/vault_originals/also theirs.txt",
    "salary.docx",
)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    src = tmp_path / "watched [1]"
    for rel in (ORIGINAL, NESTED, *KEPT):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(f"content of {rel}")
    return src


def test_sealing_puts_the_original_where_no_backup_looks(tmp_path: Path) -> None:
    source = tmp_path / "salary.txt"
    source.write_text("1000")
    result = seal_copy_on_disk(source, tmp_path, passphrase="a long passphrase 123")
    original = Path(result["quarantined_original_path"])
    assert earlier.holds_sealed_originals(original.parent.parent, original.parent.name)


def test_what_is_counted_leaves_the_originals_out(folder: Path, tmp_path: Path) -> None:
    assert sorted(take_picture(folder)) == sorted(KEPT)
    copy = tmp_path / "copy"
    for rel in KEPT:
        (copy / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(folder / rel, copy / rel)
    checked = verify_copy(folder, copy)
    assert checked["ok"] and checked["checked"] == len(KEPT)
    plan = earlier.look(folder, tmp_path / "new", method="rsync", excluded=[], skipped=[])
    assert plan.need == sum((folder / rel).stat().st_size for rel in KEPT)
    record = {"path": str(folder), "exclude": []}
    assert _left_out(PurePath(ORIGINAL), record)
    assert _left_out(PurePath(NESTED), record)
    assert not any(_left_out(PurePath(rel), record) for rel in KEPT)
    # A project folder that is the quarantine itself, or lies in it.
    inside = {"path": str(folder / ".solid_quarantine"), "exclude": []}
    assert _left_out(PurePath("vault_originals/1_salary.txt"), inside)


def test_robocopy_is_told_each_folder_by_its_path(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> object:
        said.append(cmd)
        raise OSError("not run here")

    monkeypatch.setattr(long_run, "run", run)
    with pytest.raises(OSError):
        mirror_project_folder(folder, str(tmp_path / "place"), "one", method="robocopy")
    left_out = said[0][said[0].index("/XD") + 1 :]
    src = folder.resolve()
    assert str(src / Path(ORIGINAL).parent) in left_out
    assert str(src / Path(NESTED).parent) in left_out
    # Named before it is there: a file may be sealed while robocopy is copying.
    later = tmp_path / "later"
    (later / "inner").mkdir(parents=True)
    said.clear()
    with pytest.raises(OSError):
        mirror_project_folder(
            later,
            str(tmp_path / "place"),
            "two",
            method="robocopy",
            watched=[str(later / "inner"), str(tmp_path / "elsewhere")],
        )
    named = said[0][said[0].index("/XD") + 1 :]
    assert str(later.resolve() / ".solid_quarantine" / "vault_originals") in named
    assert str(later.resolve() / "inner" / ".solid_quarantine" / "vault_originals") in named
    assert not any("elsewhere" in name for name in named)
    assert "vault_originals" not in left_out
    assert str(src / "vault_originals") not in left_out


def _files_of(copy: Path) -> list[str]:
    return sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file())


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
def test_a_plain_copy_takes_the_sealed_copy_and_not_the_original(
    folder: Path, tmp_path: Path
) -> None:
    result = mirror_project_folder(folder, str(tmp_path / "place"), "one", method="rsync")
    assert result["status"] == "ok" and result["verification"]["ok"]
    assert _files_of(Path(result["dest"])) == sorted(KEPT)


@pytest.mark.skipif(not restic.available(), reason="restic is not installed")
def test_restic_takes_the_sealed_copy_and_not_the_original(folder: Path, tmp_path: Path) -> None:
    password = tmp_path / "password"
    password.write_text("only for this test")
    repository = str(tmp_path / "repository")
    env = {"RESTIC_PASSWORD_FILE": str(password)}
    assert restic.init(repository, env=env).returncode == 0
    result = run_restic_backup([folder], repository=repository, password_file=str(password))
    assert result["status"] == "ok", result
    target = tmp_path / "back"
    proc = subprocess.run(
        [shutil.which("restic"), "-r", repository, "restore", "latest", "--target", str(target)],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    (got,) = [p for p in target.rglob("watched*") if p.is_dir()]
    assert _files_of(got) == sorted(KEPT)
