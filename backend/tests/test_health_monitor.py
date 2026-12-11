import subprocess
from pathlib import Path

from app.services.health_monitor import inspect_folder_backup_status


def test_detects_unbacked_up_plain_folder(tmp_path: Path) -> None:
    proj = tmp_path / "client_work"
    proj.mkdir()
    status, notes = inspect_folder_backup_status(str(proj))
    assert status == "UNBACKED_UP"
    assert notes


def test_detects_cloud_synced_path(tmp_path: Path) -> None:
    proj = tmp_path / "OneDrive" / "ProjectAlpha"
    proj.mkdir(parents=True)
    status, _ = inspect_folder_backup_status(str(proj))
    assert status == "CLOUD_SYNCED"


def test_detects_git_no_remote(tmp_path: Path) -> None:
    repo = tmp_path / "local_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    status, _ = inspect_folder_backup_status(str(repo))
    assert status == "GIT_NO_REMOTE"


def test_detects_missing_folder(tmp_path: Path) -> None:
    status, _ = inspect_folder_backup_status(str(tmp_path / "does_not_exist"))
    assert status == "FOLDER_MISSING"
