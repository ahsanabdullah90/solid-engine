"""The backup steps against the real restic: CI installs it, other computers skip these."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.modules.backups import runner
from app.services import restic

pytestmark = pytest.mark.skipif(not restic.available(), reason="restic is not installed")

URDU = "رپورٹ.bin"


@pytest.fixture
def made_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RESTIC_PASSWORD", "made-up")
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(runner, "build_restic_env", lambda _file=None: dict(os.environ))
    monkeypatch.setattr(runner, "backup_excluded_dirs", list)
    folder, repo = tmp_path / "files", tmp_path / "repo"
    folder.mkdir()
    contents = {"report.bin": os.urandom(300_000), URDU: os.urandom(200_000)}
    for name, data in contents.items():
        (folder / name).write_bytes(data)
    assert restic.init(str(repo), env=dict(os.environ)).returncode == 0
    result = runner.run_restic_backup([folder], repository=str(repo))
    assert result["status"] == "ok", result
    return repo, result["summary"]["snapshot_id"], contents


def test_a_backup_passes_its_check_and_a_file_comes_back_the_same(
    made_backup, tmp_path: Path
) -> None:
    repo, snapshot, contents = made_backup
    checked = runner.run_restic_check(repository=str(repo), read_data_subset="100%")
    assert (checked["status"], checked["damaged"]) == ("ok", False), checked

    target = tmp_path / "restored"
    done = restic.restore_files(
        str(repo), snapshot, [URDU], target=str(target), env=dict(os.environ)
    )
    assert done.returncode == 0, done.stderr
    [restored] = [p for p in target.rglob("*") if p.is_file()]
    assert restored.name == URDU and restored.read_bytes() == contents[URDU]


def test_one_changed_byte_in_a_pack_fails_the_check_as_damage(made_backup) -> None:
    repo, _, _ = made_backup
    pack = max(repo.glob("data/*/*"), key=lambda p: p.stat().st_size)
    data = bytearray(pack.read_bytes())
    data[len(data) // 2] ^= 0xFF
    pack.chmod(0o600)  # restic keeps its packs read-only
    pack.write_bytes(data)

    checked = runner.run_restic_check(repository=str(repo), read_data_subset="100%")
    assert (checked["status"], checked["damaged"]) == ("failed", True), checked
