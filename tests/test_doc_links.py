"""The docs name only real things: every relative link and every `path/with-a-slash`."""

from __future__ import annotations

import posixpath
import re
import subprocess
from pathlib import Path, PurePosixPath

import pytest

REPO = Path(__file__).resolve().parents[1]
TOP_DOCS = ("README.md", "AGENTS.md", "STATUS.md")
# The docs shorten paths: `services/x.py` is under backend/app, `api/x.ts` under frontend/src.
SHORT_FOR = ("", "backend", "backend/app", "frontend", "frontend/src")
CODE = re.compile(r"`([^`]+)`")
LINK = re.compile(r"\]\(([^)\s]+)|^\s*\[[^\]]+\]:\s+(\S+)")

# Folders that a clone does not hold. A path to the folder or into it is not checked.
MADE_LATER = {
    ".solid_runtime": "database and status files, made when the app runs",
    ".solid_logs": "logs, made when the app runs",
    ".solid_models": "models, made when one is downloaded",
    ".solid_cache": "thumbnails and crash reports, made when the app runs",
    ".solid_quarantine": "files set aside, made when the app runs",
    "backend/.venv": "Python environment, made by the first start",
    "frontend/dist": "built screens, made by the launcher",
    ".vscode": "editor settings, kept on one computer",
    ".idea": "editor settings, kept on one computer",
}
# Single code spans that are not a path in this repository, written exactly as in the doc.
NOT_IN_REPO = {
    ".local/machine-notes.md": "notes about one computer, never committed",
    ".claude/settings.local.json": "AI tool settings, kept on one computer",
    "addons/": "folder made in an installed app's data folder",
    "assets/": "folder of the built screens",
    "bundled/": "folder made by the installer build",
    "machines/<name>.json": "placeholder, for a file on the machine-setup branch",
    "app/modules/<name>": "placeholder",
    "app/modules/<name>/": "placeholder",
    "<watched_root>/.solid_quarantine/YYYY-MM-DD/<asset_id>_<filename>": "placeholder",
    ".venv/bin/...": "pattern for several programs",
    "services/naming.wanted_name": "a function, not a file",
    "try/catch/finally": "code words",
    "BAAI/bge-m3": "model name",
    "intfloat/multilingual-e5-small": "model name",
    "Xenova/multilingual-e5-small": "model name",
}


def _docs() -> list[str]:
    return [*TOP_DOCS, *sorted(f"docs/{p.name}" for p in (REPO / "docs").glob("*.md"))]


def _read(doc: str) -> str:
    return (REPO / doc).read_text(encoding="utf-8")


def _is_path(span: str) -> bool:
    # A leading slash is a web address of the app; a span with spaces is a command or a phrase.
    return (
        "/" in span
        and not span.startswith("/")
        and "://" not in span
        and not any(char.isspace() for char in span)
    )


def _references(text: str) -> tuple[list[str], list[str]]:
    """The code spans that are paths, and the relative link targets, outside code blocks."""
    spans: list[str] = []
    links: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        spans += [span for span in CODE.findall(line) if _is_path(span)]
        for groups in LINK.findall(CODE.sub("", line)):
            target = "".join(groups)
            if "://" not in target and not target.startswith(("#", "mailto:")):
                links.append(target.split("#")[0])
    assert not fenced, "a code block is never closed, so the lines after it were not checked"
    return spans, links


def _with_folders(files: list[str]) -> set[str]:
    return set(files) | {str(folder) for name in files for folder in PurePosixPath(name).parents}


def _repo_paths() -> set[str]:
    """Files git has or would add, and their folders, spelled exactly (also on Windows)."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO,
        capture_output=True,
        check=True,
    ).stdout.decode()
    return _with_folders([name for name in listed.split("\0") if name])


def _expand(path: str) -> list[str]:
    """`a/{b,c}.md` as `a/b.md` and `a/c.md`."""
    choice = re.search(r"\{([^{}]*,[^{}]*)\}", path)
    if choice is None:
        return [path]
    head, tail = path[: choice.start()], path[choice.end() :]
    return [each for word in choice[1].split(",") for each in _expand(head + word + tail)]


def _join(base: str, path: str) -> str:
    return posixpath.normpath(posixpath.join(base, path))


def _found(pattern: str, real: set[str]) -> bool:
    # A star stands for part of one name, never for a slash.
    regex = re.compile(re.escape(pattern).replace(r"\*", "[^/]*"))
    return any(regex.fullmatch(path) for path in real)


def _inside(span: str, folder: str) -> bool:
    return span == folder or span.startswith(folder + "/")


def _is_excepted(span: str) -> bool:
    return span in NOT_IN_REPO or any(_inside(span, folder) for folder in MADE_LATER)


def _missing(doc: str, text: str, real: set[str]) -> list[str]:
    """What `doc` names that is not in `real`, as written."""
    spans, links = _references(text)
    # A link starts from the doc's own folder, as it does when the page is read.
    folder = posixpath.dirname(doc)
    missing = [link for link in links if not _found(_join(folder, link), real)]
    missing += [
        span
        for span in spans
        if not _is_excepted(span)
        and not all(
            any(_found(_join(base, path), real) for base in SHORT_FOR) for path in _expand(span)
        )
    ]
    return missing


def test_every_path_and_link_in_the_docs_is_real() -> None:
    real = _repo_paths()
    missing = [f"{doc}: {name}" for doc in _docs() for name in _missing(doc, _read(doc), real)]
    assert missing == [], "This file does not exist, or add it to NOT_IN_REPO with a reason"


def test_no_exception_is_left_over() -> None:
    spans = [span for doc in _docs() for span in _references(_read(doc))[0]]
    unused = [name for name in NOT_IN_REPO if name not in spans]
    unused += [folder for folder in MADE_LATER if not any(_inside(span, folder) for span in spans)]
    assert unused == [], "No doc names this any more: remove it from the list"


def test_the_docs_are_really_read() -> None:
    assert set(_docs()) >= {
        "README.md",
        "AGENTS.md",
        "STATUS.md",
        "docs/ARCHITECTURE.md",
        "docs/ENGINEERING.md",
        "docs/SETUP.md",
    }
    spans, links = _references(_read("README.md"))
    assert "./start.sh" in spans
    assert "docs/SETUP.md" in links


def test_paths_and_links_are_picked_out_of_markdown() -> None:
    text = """\
See [setup](SETUP.md#ports), [rules](../AGENTS.md), [site](https://example.com/a), [up](#top).
Run `./start.sh`, `app/x.py` or `python a/b.py`; call `/api/health` over `https://`, not `x.py`.
[`tools/thing`](../tools/thing/README.md)
[ref]: adr/one.md
   ```powershell
cd `not/this` [nor](this.md)
   ```
"""
    assert _references(text) == (
        ["./start.sh", "app/x.py", "tools/thing"],
        ["SETUP.md", "../AGENTS.md", "../tools/thing/README.md", "adr/one.md"],
    )


def test_a_code_block_left_open_fails() -> None:
    with pytest.raises(AssertionError):
        _references("```\n`a/b`\n")


def test_wrong_names_are_reported() -> None:
    real = _with_folders(
        ["AGENTS.md", "docs/SETUP.md", "backend/app/services/a.py", "tools/one/README.md"]
    )
    text = (
        "[a](SETUP.md) [b](../AGENTS.md) [c](GONE.md) [d](AGENTS.md)\n"
        "`services/a.py` `services/b.py` `Services/a.py` `tools/*/README.md` `tools/*/a.py`\n"
        "`docs/{SETUP,GONE}.md` `.solid_logs/x.json` `app/modules/<name>` `app/modules/<x>`\n"
        "`backend/app/` `backend/.venvs/python`\n"
    )
    assert _missing("docs/X.md", text, real) == [
        "GONE.md",
        "AGENTS.md",
        "services/b.py",
        "Services/a.py",
        "tools/*/a.py",
        "docs/{SETUP,GONE}.md",
        "app/modules/<x>",
        "backend/.venvs/python",
    ]
