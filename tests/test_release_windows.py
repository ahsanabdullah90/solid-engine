"""The release build's own checks. The build itself runs on the Windows runner."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github" / "scripts"))

import build_windows as build
import pytest
import release_windows as release


def refusal(**changes: object) -> str | None:
    facts = {"tags": ["v2.1.0"], "version": "2.1.0", "on_main": True, "changed": ""}
    return release.tag_refusal(**{**facts, **changes})  # type: ignore[arg-type]


def test_only_the_tagged_commit_on_main_is_a_release() -> None:
    assert refusal() is None
    assert "tag v2.1.0" in (refusal(tags=["v2.0.0"]) or "")
    assert "not on main" in (refusal(on_main=False) or "")
    assert "changed" in (refusal(changed=" M backend/app/main.py") or "")


def test_every_file_that_is_not_the_same_is_named(tmp_path: Path) -> None:
    for name, content in (("a/x", "1"), ("a/y", "1"), ("a/z", "1"), ("b/x", "1"), ("b/y", "2")):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    (tmp_path / "b" / "new").write_text("1", encoding="utf-8")

    found = release.differences(
        release.file_list(tmp_path / "a"), release.file_list(tmp_path / "b")
    )

    assert found == [
        "only in the second build: new",
        "differs: y",
        "only in the first build: z",
    ]


def test_nothing_is_left_of_the_launchers_that_differ_between_builds(tmp_path: Path) -> None:
    scripts = tmp_path / "Scripts"
    info = tmp_path / "Lib" / "site-packages" / "tool-1.0.dist-info"
    scripts.mkdir()
    info.mkdir(parents=True)
    (scripts / "tool.exe").write_bytes(b"built at noon")
    (info / "RECORD").write_bytes(b"../../Scripts/tool.exe,sha256=abc,13\r\ntool.py,sha256=x,1\r\n")

    build.drop_launchers(tmp_path)

    assert not (scripts / "tool.exe").exists()
    assert (info / "RECORD").read_bytes() == b"tool.py,sha256=x,1\r\n"


def test_compiled_files_do_not_depend_on_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[tuple[tuple[str, ...], dict[str, str]]] = []
    monkeypatch.setenv("PYTHONPATH", "elsewhere")
    monkeypatch.setattr(build, "run", lambda *command, env: ran.append((command, env)))

    build.compile_all(tmp_path / "python.exe", tmp_path)

    command, env = ran[0]
    assert "-I" not in command  # it would ignore the seed
    assert env["PYTHONHASHSEED"] == "0"
    assert "PYTHONPATH" not in env
    assert "-j" not in command  # the workers' share of the files differs with every build


def test_a_build_that_does_not_start_or_install_is_not_a_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def run(command: list[str], **_: object) -> SimpleNamespace:
        ran.append(Path(command[1]).name)
        return SimpleNamespace(returncode=int(command[1].endswith("install_windows.py")))

    monkeypatch.setattr(release.subprocess, "run", run)

    with pytest.raises(release.ReleaseError, match="install_windows"):
        release.try_what_was_packed(tmp_path, tmp_path / "Setup.exe")

    assert ran == ["smoke_windows.py", "install_windows.py"]


def test_a_fingerprint_is_written_beside_its_file(tmp_path: Path) -> None:
    setup = tmp_path / "Setup.exe"
    setup.write_bytes(b"the installer")

    digest = release.fingerprint(setup)

    assert (tmp_path / "Setup.exe.sha256").read_text(encoding="ascii") == digest
    assert len(digest) == 64


def built(out: Path) -> Path:
    (out / "releases").mkdir(parents=True)
    for name in ("App-win-Setup.exe", "App-2.0.0-full.nupkg"):
        (out / "releases" / name).write_bytes(name.encode())
        release.fingerprint(out / "releases" / name)
    (out / "files.sha256").write_text("listed", encoding="utf-8")
    return out


def draft_with(
    out: Path, monkeypatch: pytest.MonkeyPatch, *, tags_there: str
) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    def gh(*args: str) -> str:
        calls.append(args)
        return tags_there

    monkeypatch.setattr(release, "gh", gh)
    monkeypatch.setattr(release, "check_release", lambda: "2.0.0")
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/app")
    release.draft(out)
    return calls


def test_the_five_files_go_into_a_draft_and_nothing_is_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = draft_with(built(tmp_path), monkeypatch, tags_there="db-files-1\n")

    command = calls[-1]
    assert command[:3] == ("release", "create", "v2.0.0")
    assert {"--draft", "--verify-tag", "--latest=false"} <= set(command)
    assert [Path(part).name for part in command[3 : command.index("--repo")]] == [
        "files.sha256",
        "App-win-Setup.exe",
        "App-win-Setup.exe.sha256",
        "App-2.0.0-full.nupkg",
        "App-2.0.0-full.nupkg.sha256",
    ]


def test_a_release_or_draft_that_is_there_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(release.ReleaseError, match="already there"):
        draft_with(built(tmp_path), monkeypatch, tags_there="v2.0.0\n")


def test_a_missing_file_stops_the_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (built(tmp_path) / "releases" / "App-win-Setup.exe.sha256").unlink()

    with pytest.raises(release.ReleaseError, match="Missing"):
        draft_with(tmp_path, monkeypatch, tags_there="")


def test_a_file_that_changed_after_the_test_is_not_uploaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (built(tmp_path) / "releases" / "App-win-Setup.exe").write_bytes(b"something else")

    with pytest.raises(release.ReleaseError, match="changed after"):
        draft_with(tmp_path, monkeypatch, tags_there="")


def test_every_action_of_the_release_build_is_pinned_to_a_commit() -> None:
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/release.yml").read_text(
        encoding="utf-8"
    )
    used = [line.split("uses:")[1].split()[0] for line in workflow.splitlines() if "uses:" in line]

    assert used and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action) for action in used)


def test_only_the_last_step_of_the_release_build_holds_the_token() -> None:
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/release.yml").read_text(
        encoding="utf-8"
    )
    before, last = workflow.split("- name: Put the files in a draft release")

    assert "github.token" not in before and "secrets." not in workflow
    assert "github.token" in last
    assert "persist-credentials: false" in before
    assert before.count('token: ""') == 2  # the setup actions would take it by default
    assert "upload-artifact" not in workflow
