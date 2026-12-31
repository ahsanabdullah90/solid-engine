"""What the backup routes answer."""

from __future__ import annotations

from typing import Any

from app.answer import Answer


class RestoreCheck(Answer):
    check: str
    ok: bool
    detail: str


class RestoreTestReport(Answer):
    passed: bool
    checks: list[RestoreCheck]
    tested_at: str


class Snapshot(Answer):
    """One row of the backup history."""

    id: str
    action_type: str
    created_at: str
    destination: str | None
    sha256: str | None
    size_bytes: int | None
    status: str
    snapshot_id: str | None
    projects: list[str]
    restore_test: RestoreTestReport | None


class DrillCouldNot(Answer):
    at: str
    why: str


class DrillResult(Answer):
    tested_at: str
    passed: bool
    damaged: bool
    reason: str | None
    files: dict[str, int]
    damaged_names: list[str]


class DrillStatus(Answer):
    """The weekly restore test. `stuck`: it has not been possible for four weeks."""

    enabled: bool
    next_due_at: str | None
    waiting_since: str | None
    could_not: DrillCouldNot | None
    stuck: bool
    left_over: str | None
    result: DrillResult | None


class DrillRun(Answer):
    """How one "Test now" ended."""

    passed: bool | None
    message: str | None


class Schedule(Answer):
    id: str
    name: str
    kind: str
    cadence: str
    hour: int
    minute: int
    weekday: int
    enabled: bool
    last_run_at: str | None
    last_status: str | None
    next_run_at: str | None


class RunResult(Answer):
    """How one run ended. What else it says depends on the tool that ran."""

    status: str
    reason: str | None = None
    error: str | None = None


class CloudFolder(Answer):
    name: str
    path: str


class DrivePlace(Answer):
    path: str
    label: str | None
    removable: bool
    free_bytes: int
    total_bytes: int


class PlaceSuggestions(Answer):
    drives: list[DrivePlace]
    cloud_folders: list[CloudFolder]


class Method(Answer):
    method: str
    label: str
    keeps_versions: bool
    encrypted: bool
    reason: str | None


class Place(Answer):
    """The chosen place and how backups run there."""

    configured_target: str | None
    method: Method
    restic_set_up: bool
    cloud_target: bool
    cloud_folders: list[CloudFolder]


class DatabaseSize(Answer):
    count: int | None
    bytes: int | None
    on_this_computer: bool | None = None


class FileSize(Answer):
    bytes: int | None
    reason: str | None
    earlier_bytes: int | None = None  # versions a later plain copy replaced
    earlier_folder: str | None = None


class Sizes(Answer):
    database: DatabaseSize
    files: FileSize
    plain_dumps_in_cloud: int | None = None
    plain_dump_folders: list[str] | None = None


class LastBackup(Answer):
    created_at: str
    status: str
    unread_files: int | None = None  # both only for an incomplete run
    unread_paths: list[str] | None = None


class LastRestoreTest(Answer):
    tested_at: str
    passed: bool
    backup_created_at: str | None  # the backup that was tested, if it is still listed


class LocalCopy(Answer):
    """What the latest full backup left on this side."""

    created_at: str
    status: str
    database_only: bool
    place: str | None  # None: the database copy on this computer


class OffsiteCopy(Answer):
    """The latest run that used restic or went to a cloud place."""

    created_at: str
    status: str
    offsite: bool  # False: a repository on a drive, not counted as off-site
    sent: bool
    with_database: bool


class RecentSnapshot(Answer):
    id: str
    dest_path: str | None
    sha256: str | None
    created_at: str
    details: dict[str, Any] | None


class BackupStatus(Place):
    cloud_warning: str | None
    keep_db_copies: int
    sizes: Sizes
    restic_repository_configured: bool
    restic_repository: str | None  # where it is, for a restore by hand
    restic_offsite: bool
    local_copy: LocalCopy | None
    offsite_copy: OffsiteCopy | None
    available_tools: dict[str, bool]
    plain_copies_in_cloud: list[str]
    last_backup: LastBackup | None
    last_restore_test: LastRestoreTest | None
    recent_snapshots: list[RecentSnapshot]


class KeptCopies(Answer):
    keep_db_copies: int


class ResticSetup(Answer):
    repository: str
    recovery_key: str | None  # None: the key the owner already has opens it
    message: str
