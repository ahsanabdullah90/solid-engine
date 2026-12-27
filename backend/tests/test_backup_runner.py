from pathlib import Path

from app.services.backup_runner import is_rclone_remote, is_robocopy_success
from app.services.database_copy import prune_old_snapshots


def test_rclone_remote_vs_windows_drive() -> None:
    assert is_rclone_remote("gdrive:SolidEngineBackups")
    assert is_rclone_remote("b2:my-bucket/solid")
    assert not is_rclone_remote("D:\\Backups\\SolidEngine")
    assert not is_rclone_remote("C:/Backups")
    assert not is_rclone_remote("/mnt/external/backups")


def test_robocopy_exit_codes() -> None:
    assert is_robocopy_success(0)
    assert is_robocopy_success(1)
    assert is_robocopy_success(7)
    assert not is_robocopy_success(8)
    assert not is_robocopy_success(16)


def test_prune_old_snapshots_keeps_latest(tmp_path: Path) -> None:
    for i in range(5):
        f = tmp_path / f"solid_engine_2026-12-0{i}_000000.dump"
        f.write_bytes(b"dump")
    removed = prune_old_snapshots(tmp_path, keep_latest=3)
    assert len(removed) == 2
    assert len(list(tmp_path.glob("*.dump"))) == 3
