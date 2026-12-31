"""A folder is the same folder however it is spelled, and a short text is not a folder."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.services.approvals import is_allowed_move_folder
from app.services.folder_guard import project_folder_refusal, unsafe_folder_reason
from app.services.storage_places import full_path, is_inside, plain_path


@pytest.mark.parametrize(
    ("said", "plain"),
    [
        ("\\\\?\\C:\\Users\\a", "C:\\Users\\a"),
        ("//?/c:/data", "c:\\data"),
        ("\\\\?\\UNC\\server\\share\\x", "\\\\server\\share\\x"),
        ("C:\\plain", "C:\\plain"),
        ("/home/a/b", "/home/a/b"),
    ],
)
def test_the_long_form_of_a_windows_path_is_read_as_the_plain_one(said: str, plain: str) -> None:
    assert plain_path(said) == plain


@pytest.mark.parametrize(
    "said", ["\\\\.\\C:", "\\\\?\\Volume{1}\\x", "\\\\?\\GLOBALROOT\\x", "\\??\\C:\\x"]
)
def test_a_device_path_is_refused(said: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="device"):
        plain_path(said)
    assert full_path(said) is None
    assert project_folder_refusal(said, [tmp_path]) is not None


@pytest.mark.parametrize("said", ["Invoices", "./Invoices", "", "..", "a/b"])
def test_a_text_that_is_not_a_full_path_is_not_a_target(said: str, tmp_path: Path) -> None:
    assert full_path(said) is None
    assert project_folder_refusal(said, []) is not None
    assert is_allowed_move_folder(said, [str(Path.cwd())]) is None


def test_another_spelling_of_a_protected_folder_is_the_same_folder(tmp_path: Path) -> None:
    app = tmp_path / "app"
    (app / "inner").mkdir(parents=True)
    other = tmp_path / "another name"
    try:
        other.symlink_to(app, target_is_directory=True)
    except OSError:
        pytest.skip("no links on this computer")
    assert is_inside(other / "inner", app) and is_inside(app / "inner", other)
    assert unsafe_folder_reason(other / "inner", [app]) is not None
    assert not is_inside(tmp_path / "beside", app)


def test_one_folder_reached_by_two_names_that_do_not_resolve_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a share of this PC or a mapped drive: the text differs, the folder does not."""
    app = tmp_path / "app"
    (app / "inner").mkdir(parents=True)
    share = tmp_path / "share"
    share.mkdir()
    real_stat = Path.stat

    def stat(self: Path, **kwargs: object) -> os.stat_result:
        return real_stat(app if self == share else self, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", stat)
    assert is_inside(share / "file.txt", app)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows spellings")
def test_on_windows_a_share_of_this_computer_is_the_folder_itself(tmp_path: Path) -> None:
    inner = tmp_path / "app" / "inner"
    inner.mkdir(parents=True)
    long_form = "\\\\?\\" + str(tmp_path / "app")
    assert unsafe_folder_reason(full_path(long_form), [tmp_path / "app"]) is not None
    drive, rest = str(tmp_path / "app").split(":", 1)
    share = Path(f"\\\\localhost\\{drive}${rest}")
    if not share.is_dir():
        pytest.skip("this computer offers no administrative share")
    assert is_inside(share / "inner", tmp_path / "app")
    assert is_inside(inner, share)
