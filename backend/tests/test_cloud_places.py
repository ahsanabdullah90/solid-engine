"""Each watched folder has its own place in the cloud, and nothing there is replaced unproven."""

import uuid
from datetime import UTC, datetime, timedelta

from app.modules.cloud_storage.cloud_reconciliation import (
    LocalFileEntry,
    RemoteFileEntry,
    own_place,
    reconcile_inventory,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
ONE, TWO = uuid.UUID("11111111-aaaa-4000-8000-000000000000"), uuid.UUID(int=2)


def _local(asset: str, folder: uuid.UUID, md5: str) -> LocalFileEntry:
    return LocalFileEntry(
        asset_id=asset,
        abs_path=f"/{folder.hex[:2]}/a.txt",
        rel_path="a.txt",
        filename="a.txt",
        size_bytes=1,
        md5=md5,
        sha256=None,
        modified_at=NOW,
        own_path=f"{own_place(folder)}/a.txt",
    )


def _remote(path: str, md5: str) -> RemoteFileEntry:
    return RemoteFileEntry(
        remote_item_id=path,
        remote_path=path,
        filename="a.txt",
        size_bytes=1,
        md5=md5,
        sha256=None,
        modified_at=NOW - timedelta(days=1),
    )


def _by_asset(items: list) -> dict:
    return {i.asset_id: (i.state, i.remote_path) for i in items}


def test_the_place_is_the_folders_id_only() -> None:
    assert own_place(ONE) == "Solid Engine/11111111"


def test_two_folders_with_one_file_name_do_not_share_a_path() -> None:
    found = reconcile_inventory([_local("x", ONE, "1"), _local("y", TWO, "2")], [])

    assert _by_asset(found) == {
        "x": ("NEEDS_UPLOAD", "Solid Engine/11111111/a.txt"),
        "y": ("NEEDS_UPLOAD", "Solid Engine/00000000/a.txt"),
    }


def test_only_the_file_checked_as_equal_keeps_a_shared_path() -> None:
    found = reconcile_inventory(
        [_local("x", ONE, "1"), _local("y", TWO, "2")],
        [_remote("a.txt", "1")],
        frozenset({("y", "a.txt", "1")}),
    )

    assert _by_asset(found) == {
        "x": ("SYNCED_VERIFIED", "a.txt"),
        "y": ("NEEDS_UPLOAD", "Solid Engine/00000000/a.txt"),
    }


def test_only_a_copy_uploaded_from_here_is_updated() -> None:
    mine = frozenset({("x", "a.txt", "old")})
    updated = reconcile_inventory([_local("x", ONE, "new")], [_remote("a.txt", "old")], mine)
    assert _by_asset(updated) == {"x": ("NEEDS_CLOUD_UPDATE", "a.txt")}

    # Changed in the cloud since, or put there by someone else: left alone.
    other = reconcile_inventory([_local("x", ONE, "new")], [_remote("a.txt", "theirs")], mine)
    assert _by_asset(other)["x"] == ("NEEDS_UPLOAD", "Solid Engine/11111111/a.txt")
    assert _by_asset(other)[None] == ("REMOTE_ONLY", "a.txt")


def test_an_unknown_file_at_the_folders_own_place_is_never_replaced() -> None:
    place = "Solid Engine/11111111/a.txt"

    found = reconcile_inventory([_local("x", ONE, "new")], [_remote(place, "theirs")])

    assert [(i.state, i.remote_path) for i in found] == [("CONFLICT", place)]
