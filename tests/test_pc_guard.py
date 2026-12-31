"""The lock on commands refuses what can damage a computer; the pictures show what changed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools.pc_guard import guard, hook

CLONE = "C:/work/solid-engine"
CONFIG = {"evidence": "C:/work/evidence", "allow": ["git stash drop"]}

REFUSED = [
    "rm -rf .",
    "rm -rf /",
    "rm ..",
    "rm notes.txt",
    "Remove-Item -Recurse -Force .",
    "remove-item ./frontend -r",
    "ri ..\\other",
    "rmdir /s /q C:\\Users",
    "rd /s .",
    "del /q *.py",
    "mv frontend /tmp/x",
    "Move-Item . D:\\old",
    "robocopy . D:\\copy /MIR",
    "ruff format .",
    "python -m ruff format backend",
    "ruff check --fix .",
    "black ..",
    "npx prettier --write .",
    "pip install requests",
    "python -m pip install -U pip",
    "py -3.12 -m pip install x",
    "npm install -g typescript",
    "uv pip install requests",
    "winget install Python.Python.3.12",
    "git clean -xdf",
    "git reset --hard HEAD~1",
    "git checkout -f main",
    "git checkout -- .",
    "git push --force",
    "git -C C:/Elsewhere/x/project status",
    "git -c alias.st='!rm -rf .' st",
    'powershell -Command "Remove-Item ."',
    "powershell -EncodedCommand SQBFAFgA",
    'cmd /c "del /s /q ."',
    "bash -c 'rm -rf ~'",
    "python -c \"import shutil; shutil.rmtree('.')\"",
    "Get-ChildItem | ForEach-Object { Remove-Item $_ }",
    "iex $x",
    "find . -name '*.py' -delete",
    "git status && rm -rf build",
    "git status; del x",
    "echo $(rm -rf .)",
    "r^m -rf .",
    "$tool -rf .",
    'echo "unfinished',
    "echo x > C:/Elsewhere/x/file.py",
    "echo x > ../outside.txt",
    "echo x > .claude/settings.local.json",
    "Set-Content -Path C:/Windows/a.txt -Value x",
    "Copy-Item notes.txt C:/Elsewhere/x/notes.txt",
    "cp a.py $HOME/a.py",
    "curl https://example.com -o C:/Elsewhere/x/a.exe",
    "cd C:/Elsewhere/x ; echo x > a.txt",
    "python C:/Elsewhere/x/script.py",
    "git reset $mode",
    "C:\\Elsewhere\\x\\Desktop\\fix.ps1",
    "sed -i s/a/b/ backend/app/config.py",
    "node -e \"require('fs')\"",
    "Expand-Archive a.zip -DestinationPath C:/Elsewhere/x",
    "icacls . /grant Everyone:F",
    "uvx ruff format .",
    "pipx run black .",
    "npm run format",
    "yarn add left-pad",
    "pnpm add left-pad",
    "rclone delete remote:",
    "rclone sync . remote:",
    "psql -c 'drop table x'",
    "dropdb solid_engine",
    "pg_ctl stop",
    "taskkill /f /im python.exe",
    "Stop-Process -Name python",
    "shutdown /s",
    "setx PATH x",
    "docker run x",
    "opencode run",
    "code x",
    "Out-File -InputObject x -OutFile:C:/Elsewhere/x/a",
    "Set-Content -Path:C:/Elsewhere/x/a -Value y",
    "curl --output=C:/Elsewhere/x/a https://example.com",
    "git diff --output=C:/Elsewhere/x/a",
    "git archive -o C:/Elsewhere/x/a.zip HEAD",
    "git clone . C:/Elsewhere/x/copy",
    "git worktree add C:/Elsewhere/x/tree",
    "git stash",
    "git stash push -u",
    "git rebase main",
    "git checkout HEAD backend/app/config.py",
    "backend\\.venv\\Scripts\\python.exe -m pip install --target C:/Elsewhere/x requests",
    "python -m pytest -q tests",
    "pip install -r backend/requirements.txt",
    "backend\\.venv\\Scripts\\python.exe -m pytest --basetemp=. tests",
    "backend\\.venv\\Scripts\\python.exe fix.py",
    "backend\\.venv\\Scripts\\ruff.exe check --add-noqa app",
    "Get-Content .env",
    "type .env",
    "cat ./.e*",
    "Copy-Item .env C:/work/evidence/x.txt",
    "Copy-Item .env.example .env",
    "Get-ChildItem -Recurse . | Get-Content",
    "grep -r KEY .",
    "Get-ChildItem Env:",
    "git branch -d old",
    "git pull",
    "git fetch origin main:main",
    "git commit --amend",
    "git commit --no-verify -m x",
    "git commit -n -m x",
    "Get-Clipboard",
    "Get-Credential",
    ".\\create-shortcut.ps1",
    "New-Item -ItemType Junction -Path link -Target C:/Elsewhere/x",
    "hostname newname",
    "Copy-Item -Recurse . C:/work/evidence/all",
]

ALLOWED = [
    "git status",
    "git fetch origin",
    "git pull --ff-only",
    "git log --oneline -5",
    "git log main..HEAD",
    "git switch -c topic",
    "git branch --show-current",
    "git stash list",
    "git stash drop",
    "backend\\.venv\\Scripts\\python.exe .github/scripts/check_pr_rules.py --base origin/main",
    "backend\\.venv\\Scripts\\python.exe -m pytest -q tests",
    "backend\\.venv\\Scripts\\python.exe -m pytest -q tests 2>&1",
    "backend\\.venv\\Scripts\\python.exe -m pip install -r backend/requirements.txt",
    "backend\\.venv\\Scripts\\ruff.exe check app tests",
    "backend\\.venv\\Scripts\\ruff.exe format --check app",
    "cd frontend; npm.cmd run typecheck",
    "cd frontend && npm ci",
    "Get-ChildItem -Recurse backend -Filter *.py | Select-String TODO",
    "Get-Process | Where-Object CPU -gt 10 | Format-Table",
    "powershell -ExecutionPolicy Bypass -File stop.ps1",
    ".\\stop.ps1",
    "echo done > C:/work/evidence/note.txt",
    "Copy-Item notes.txt C:/work/evidence/notes.txt",
    "Get-Content .env.example",
    'findstr /s "def main" *.py > NUL',
    "sed -n 1,5p README.md",
    "dir C:/Users",
]


def _decide(tool: str, given: dict, config: dict = CONFIG) -> None:
    hook.decide({"tool_name": tool, "tool_input": given, "cwd": CLONE}, config, CLONE)


@pytest.mark.parametrize("command", REFUSED)
def test_a_command_that_can_damage_is_refused(command: str) -> None:
    for tool in ("Bash", "PowerShell"):
        with pytest.raises(hook.Refused):
            _decide(tool, {"command": command})


@pytest.mark.parametrize("command", ALLOWED)
def test_a_normal_command_passes(command: str) -> None:
    _decide("PowerShell", {"command": command})


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("C:\\work\\solid-engine\\backend\\app\\x.py", True),
        ("C:/WORK/solid-engine/a.txt", True),
        ("notes.txt", True),
        ("C:/work/evidence/run.txt", True),
        ("C:/work/solid-engine-2/a.py", False),
        ("C:/work/solid-engine/../x.py", False),
        ("C:/Elsewhere/x/a.py", False),
        ("C:/work/solid-engine/tools/pc_guard/hook.py", False),
        ("C:/work/solid-engine/.local/pc-guard.json", False),
        ("C:a.py", False),
    ],
)
def test_files_are_written_only_in_the_clone_and_the_evidence(path: str, allowed: bool) -> None:
    for tool in ("Write", "Edit"):
        if allowed:
            _decide(tool, {"file_path": path})
        else:
            with pytest.raises(hook.Refused):
                _decide(tool, {"file_path": path})


def test_reading_tools_are_left_alone_but_for_the_keys() -> None:
    _decide("Read", {"file_path": "C:/Elsewhere/x/a.py"})
    with pytest.raises(hook.Refused):
        _decide("Read", {"file_path": "C:/work/solid-engine/.env"})


@pytest.mark.parametrize(
    "sent",
    [
        b"not json",
        b"{}",
        b'{"tool_name": "Bash", "tool_input": {}}',
        b'{"tool_name": "Bash", "tool_input": {"command": "rm x"}}',
    ],
)
def test_the_hook_refuses_what_it_cannot_decide(sent: bytes) -> None:
    done = subprocess.run(
        [sys.executable, "-I", hook.__file__], input=sent, capture_output=True, check=False
    )
    assert done.returncode == 2 and b"Refused by pc_guard" in done.stderr


def test_the_hook_lets_a_normal_command_through() -> None:
    sent = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}}).encode()
    done = subprocess.run(
        [sys.executable, "-I", hook.__file__], input=sent, capture_output=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_the_picture_shows_what_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clone, home = tmp_path / "clone", tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    (home / "Documents" / "mine.py").write_text("x = 1\n")
    lib = tmp_path / "python-lib"
    lib.mkdir()
    (lib / "os.py").write_text("# os\n")
    other = tmp_path / "other"
    (other / "tool").mkdir(parents=True)
    clone.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(
            [
                "git",
                "-C",
                str(clone),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                *args,
            ],
            check=True,
        )
    monkeypatch.setattr(
        guard,
        "python_files",
        lambda _clone: {
            guard.plain(p.path): guard.fingerprint(Path(p.path)) for p in guard.walk(lib)
        },
    )
    report = tmp_path / "evidence" / "before.json"
    report.parent.mkdir()
    where = ["--clone", str(clone)]

    before = ["before", "--out", str(report), "--also", str(other), *where]
    assert guard.main(before, home=home) == 0
    assert guard.main(["after", "--against", str(report), *where], home=home) == 0
    with pytest.raises(SystemExit):  # an earlier picture is never written over
        guard.main(before, home=home)

    (home / "Documents" / "mine.py").write_text("x = 2  # rewritten\n")
    (lib / "os.py").write_text("# changed\n")
    (clone / "new.txt").write_text("new\n")
    capsys.readouterr()
    assert guard.main(["after", "--against", str(report), *where], home=home) == 1
    said = capsys.readouterr().out
    assert "  Documents\n    before: code files: 1, newest " in said
    assert "\n    after:  code files: 1, newest " in said and "mine.py" not in said
    # Every look from after is kept beside the one from before, and none is written over.
    kept = sorted(p.name for p in report.parent.glob("before.after*.json"))
    assert kept == ["before.after-2.json", "before.after.json"]
    assert "Documents" in (report.parent / "before.after-2.json").read_text()
    assert "mine.py" not in (report.parent / "before.after-2.json").read_text()
    (other / "tool" / "added.py").write_text("x = 1\n")
    assert guard.main(["after", "--against", str(report), *where], home=home) == 1
    everything = ["new.txt", "Documents", "*/os.py", "*/other/tool"]
    assert (
        guard.main(["after", "--against", str(report), "--expect", *everything, *where], home=home)
        == 0
    )
    assert (
        guard.main(["after", "--against", str(report), "--expect", "new.txt", *where], home=home)
        == 1
    )
    assert "mine.py" not in report.read_text()


def test_the_base_python_of_a_venv_is_found() -> None:
    base, folders = guard.base_of(Path(sys.executable))
    assert base.is_file() and folders[0].is_dir()
