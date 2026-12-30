"""The release build's own checks. The build itself runs on the Windows runner."""

from __future__ import annotations

import sys
from pathlib import Path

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
