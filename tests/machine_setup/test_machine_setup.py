"""Tests for the per-computer setup checklist and its shared `machine-setup` branch."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.agent_board import git_ops
from tools.machine_setup import checks, store

SECRET = "sk-ant-THIS-MUST-NEVER-LEAK-1234567890"


def _git(cwd: Path, *args: str) -> str:
    return git_ops.run_git(list(args), cwd).stdout


def _no_tools(_name: str) -> None:
    return None


def test_placeholders_and_empty_values_are_not_real() -> None:
    assert not checks.is_real_value("")
    assert not checks.is_real_value("your_anthropic_api_key_here")
    assert checks.is_real_value("sk-123")


def test_keys_from_env_report_state_only_never_values(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        f"MACHINE_NAME=Home PC\nANTHROPIC_API_KEY={SECRET}\n"
        "DEEPSEEK_API_KEY=your_deepseek_api_key_here\nBACKUP_TARGET_DIR=\n",
        encoding="utf-8",
    )
    report = checks.check_machine(tmp_path, which=_no_tools, backup_probe=lambda: None)

    assert report["machine"] == "Home PC"
    assert report["items"]["env-file"]["state"] == checks.DONE
    assert report["items"]["anthropic-key"] == {
        "state": checks.DONE,
        "how": "set in .env",
    }
    assert report["items"]["deepseek-key"]["state"] == checks.MISSING
    assert report["items"]["backup-folder"]["state"] == checks.UNKNOWN
    assert SECRET not in json.dumps(report)


def test_key_saved_in_app_counts_without_reading_it(tmp_path: Path) -> None:
    secrets = tmp_path / checks.SECRETS_DIR
    secrets.mkdir(parents=True)
    (secrets / "deepseek_api_key.secret").write_bytes(b"\x00encrypted")
    report = checks.check_machine(tmp_path, which=_no_tools, backup_probe=lambda: None)
    assert report["items"]["deepseek-key"] == {
        "state": checks.DONE,
        "how": "saved in the app",
    }
    assert report["items"]["env-file"]["state"] == checks.MISSING


@pytest.mark.parametrize(
    ("probe", "marked", "expected"),
    [
        (True, False, checks.DONE),
        (False, True, checks.MISSING),  # the running app wins over a hand mark
        (None, True, checks.DONE),
        (None, False, checks.UNKNOWN),
    ],
)
def test_backup_folder_sources(
    tmp_path: Path, probe: bool | None, marked: bool, expected: str
) -> None:
    if marked:
        checks.write_mark(tmp_path, "backup-folder", True)
    report = checks.check_machine(tmp_path, which=_no_tools, backup_probe=lambda: probe)
    assert report["items"]["backup-folder"]["state"] == expected


def test_unknown_mark_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        checks.write_mark(tmp_path, "not-a-step", True)


def test_slug_makes_safe_file_names() -> None:
    assert store.slug("Home PC / Desk") == "Home-PC-Desk"
    assert store.slug("..") == "unnamed-computer"


@pytest.fixture()
def two_clones(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "--initial-branch=main")
    clones = []
    for name in ("a", "b"):
        clone = tmp_path / name
        _git(tmp_path, "clone", str(bare), str(clone))
        _git(clone, "config", "user.name", "Test User")
        _git(clone, "config", "user.email", "test@example.com")
        clones.append(clone)
    seed = clones[0]
    (seed / "README.md").write_text("# test\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "init")
    _git(seed, "push", "-u", "origin", "main")
    return clones[0], clones[1]


def _report(machine: str, state: str) -> dict:
    return {
        "machine": machine,
        "schema": 1,
        "items": {"anthropic-key": {"state": state, "how": ""}},
    }


def test_reports_from_two_computers_share_one_branch(
    two_clones: tuple[Path, Path],
) -> None:
    a, b = two_clones
    assert store.fetch(a) is None  # branch does not exist yet

    store.publish(a, _report("Office PC", checks.MISSING))
    store.publish(b, _report("Home PC", checks.DONE))
    first = store.publish(a, _report("Office PC", checks.DONE))

    reports = store.read_reports(b, store.fetch(b))
    assert set(reports) == {"Office-PC.json", "Home-PC.json"}
    assert reports["Office-PC.json"]["items"]["anthropic-key"]["state"] == checks.DONE

    # An unchanged report makes no new commit.
    assert store.publish(a, _report("Office PC", checks.DONE)) == first
    # main and the working tree are untouched.
    assert _git(a, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert _git(a, "status", "--porcelain").strip() == ""


def test_the_running_app_is_asked_on_the_port_it_chose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def fake_fetch(url: str) -> bool:
        asked.append(url)
        return True

    monkeypatch.setattr(checks, "fetch_backup_target_chosen", fake_fetch)
    checks.check_machine(tmp_path, which=_no_tools)
    logs = tmp_path / ".solid_logs"
    logs.mkdir()
    (logs / "ports.json").write_text('{"api_port": 8003, "ui_port": 5174}', encoding="utf-8")
    checks.check_machine(tmp_path, which=_no_tools)

    assert asked == [
        "http://localhost:8000/api/backup/status",
        "http://localhost:8003/api/backup/status",
    ]
