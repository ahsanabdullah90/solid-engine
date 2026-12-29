"""Libraries are refreshed after an update, and only then (no real pip or npm runs here)."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import refresh_libs


class Project:
    """A throwaway copy of the files that decide which libraries are needed."""

    def __init__(self, root: Path) -> None:
        self.backend = root / "backend"
        self.frontend = root / "frontend"
        self.venv = self.backend / ".venv"
        self.venv.mkdir(parents=True)
        self.frontend.mkdir()
        (self.backend / "constraints.txt").write_text("a==1\n", encoding="utf-8")
        (self.backend / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        (self.frontend / "package-lock.json").write_text("{}\n", encoding="utf-8")
        self.commands: list[list[str]] = []
        self.fail: str | None = None
        self.modules: set[str] = set()
        self.npm: str | None = "npm"

    def run(self, command: list[str], folder: Path) -> int:
        self.commands.append(command)
        if self.fail and self.fail in command:
            return 1
        if command[-1] == "ci":
            assert folder == self.frontend
            (self.frontend / "node_modules").mkdir(exist_ok=True)
        elif command[-1] == "build":
            assert folder == self.frontend
            (self.frontend / "dist").mkdir(exist_ok=True)
            (self.frontend / "dist" / "index.html").write_text("built", encoding="utf-8")
        else:
            assert folder == self.backend
        return 0

    def refresh(self) -> list[list[str]]:
        self.commands = []
        refresh_libs.refresh(
            backend=self.backend,
            frontend=self.frontend,
            venv=self.venv,
            run=self.run,
            npm=self.npm,
            has_module=lambda name: name in self.modules,
        )
        return self.commands


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def installs(commands: list[list[str]]) -> list[str]:
    return [{"ci": "npm", "build": "build"}.get(c[-1], "pip") for c in commands]


def test_first_start_installs_both_and_the_next_one_does_nothing(project: Project) -> None:
    assert installs(project.refresh()) == ["pip", "npm", "build"]
    assert project.refresh() == []


def test_only_what_changed_is_installed(project: Project) -> None:
    project.refresh()
    (project.backend / "constraints.txt").write_text("a==2\n", encoding="utf-8")
    assert installs(project.refresh()) == ["pip"]
    (project.backend / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    assert installs(project.refresh()) == ["pip"]
    (project.frontend / "package-lock.json").write_text('{"a": 2}\n', encoding="utf-8")
    assert installs(project.refresh()) == ["npm", "build"]


def test_line_endings_alone_do_not_reinstall(project: Project) -> None:
    project.refresh()
    (project.backend / "constraints.txt").write_bytes(b"a==1\r\n")
    assert project.refresh() == []


def test_missing_screen_libraries_are_installed_again(project: Project) -> None:
    project.refresh()
    for item in (project.frontend / "node_modules").iterdir():
        item.unlink()
    (project.frontend / "node_modules").rmdir()
    assert installs(project.refresh()) == ["npm", "build"]


@pytest.mark.parametrize("tool", ["pip", "ci"])
def test_a_failed_update_stops_and_is_tried_again(project: Project, tool: str) -> None:
    project.refresh()
    (project.backend / "constraints.txt").write_text("a==2\n", encoding="utf-8")
    (project.frontend / "package-lock.json").write_text('{"a": 2}\n', encoding="utf-8")
    project.fail = tool

    with pytest.raises(refresh_libs.UpdateFailed, match="internet"):
        project.refresh()

    project.fail = None
    assert installs(project.refresh())[-2:] == ["npm", "build"]  # what failed is done again
    assert project.refresh() == []


def test_a_failed_update_is_retried_even_if_the_files_go_back(project: Project) -> None:
    project.refresh()
    (project.backend / "constraints.txt").write_text("a==2\n", encoding="utf-8")
    project.fail = "pip"
    with pytest.raises(refresh_libs.UpdateFailed):
        project.refresh()
    (project.backend / "constraints.txt").write_text("a==1\n", encoding="utf-8")
    project.fail = None
    assert installs(project.refresh()) == ["pip"]  # the half-finished install is repaired


def test_the_screens_are_built_again_when_what_they_are_made_from_changes(
    project: Project,
) -> None:
    source = project.frontend / "src"
    source.mkdir()
    (source / "App.tsx").write_text("one", encoding="utf-8")
    project.refresh()
    page = project.frontend / "dist" / "index.html"

    (source / "App.tsx").write_text("two", encoding="utf-8")
    assert installs(project.refresh()) == ["build"]
    (source / "App.tsx").rename(source / "Main.tsx")  # the same words under another name
    assert installs(project.refresh()) == ["build"]
    page.unlink()  # deleted by hand
    assert installs(project.refresh()) == ["build"]
    assert project.refresh() == []


def test_a_failed_build_leaves_no_old_page_to_serve(project: Project) -> None:
    project.refresh()
    (project.frontend / "index.html").write_text("<p>new</p>", encoding="utf-8")
    project.fail = "build"

    with pytest.raises(refresh_libs.UpdateFailed, match="screens could not be built"):
        project.refresh()

    assert not (project.frontend / "dist" / "index.html").exists()
    project.fail = None
    assert installs(project.refresh()) == ["build"]


def test_without_npm_the_screen_update_fails_plainly(project: Project) -> None:
    project.npm = None
    with pytest.raises(refresh_libs.UpdateFailed, match="Node"):
        project.refresh()


@pytest.mark.parametrize(
    ("modules", "extras"),
    [
        (set(), "dev,local"),
        ({"onnxruntime", "tokenizers"}, "dev,local,search"),
        ({"faster_whisper", "onnxruntime", "tokenizers"}, "dev,local,search,transcription"),
        # With the GPU add-on, nothing is added that could move what PyTorch relies on.
        ({"torch", "sentence_transformers", "faster_whisper", "onnxruntime"}, "dev,local"),
    ],
)
def test_installed_add_ons_stay_and_the_gpu_build_is_never_touched(
    project: Project, modules: set[str], extras: str
) -> None:
    project.modules = modules
    pip = project.refresh()[0]

    assert pip[1:4] == ["-m", "pip", "install"]
    assert pip[-2:] == ["-e", f".[{extras}]"]
    assert str(project.backend / "constraints.txt") in pip
    assert not {"--upgrade", "-U", "--force-reinstall", "--index-url", "uninstall"} & set(pip)
    assert not any("torch" in part or "gpu" in part for part in pip)


def test_the_script_needs_only_the_standard_library() -> None:
    tree = ast.parse(Path(refresh_libs.__file__).read_text(encoding="utf-8"))
    names = {
        (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert {name.split(".")[0] for name in names} <= set(sys.stdlib_module_names)


def test_the_running_check_works_before_the_libraries_are_updated() -> None:
    """After an update it runs on the old libraries, so it must not need the database ones."""
    script = Path(refresh_libs.__file__).with_name("local_services.py")
    probe = (
        "import runpy, sys; sys.modules['sqlalchemy'] = None; "
        f"sys.argv = ['local_services.py', 'check-running']; "
        f"runpy.run_path({str(script)!r}, run_name='__main__')"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
