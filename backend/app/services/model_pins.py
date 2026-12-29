"""The one list of models the app downloads: repository, exact version and size.

Install asks for that commit and nothing else, so a changed or taken-over repository changes
nothing on this computer. A new model version is a change to this list, reviewed like any code.
Loading reads from disk only (see the callers): the pinned copy, or else the copy an earlier
version of the app downloaded as ``main``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.config import models_hub_dir

_COMMIT = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Pin:
    repo: str
    commit: str  # the full 40 characters, never a branch or a tag
    mb: int  # what Install downloads


SEARCH = Pin("BAAI/bge-m3", "5617a9f61b028005a4858fdac845db406aefb181", 2300)
# The small search model (intfloat/multilingual-e5-small), converted to int8 ONNX.
SEARCH_SMALL = Pin("Xenova/multilingual-e5-small", "761b726dd34fb83930e26aab4e9ac3899aa1fa78", 135)
SCAN_LAYOUT = Pin(
    "docling-project/docling-layout-heron", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8", 172
)
SCAN_TABLES = Pin(  # the release docling calls v2.3.0
    "docling-project/docling-models", "fc0f2d45e2218ea24bce5045f58a389aed16dc23", 358
)
SPEECH = {
    "base": Pin("Systran/faster-whisper-base", "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66", 148),
    "small": Pin("Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120", 486),
    "medium": Pin(
        "Systran/faster-whisper-medium", "08e178d48790749d25932bbc082711ddcfdfbc4f", 1531
    ),
}


def local_copy(repo: str, commit: str, complete: Callable[[Path], bool]) -> Path | None:
    """The folder of a copy on this computer that ``complete`` finds whole. Reads the disk only.

    The model library is not asked: it keeps the repository's whole file list and calls a copy
    unfinished when we downloaded only some of the files, which is what Install does.
    """
    kept = models_hub_dir() / f"models--{repo.replace('/', '--')}"
    for wanted in (commit, "main"):  # main: downloaded before versions were pinned
        revision = wanted
        if wanted == "main":  # a branch is a file that names its commit
            try:
                revision = (kept / "refs" / "main").read_text(encoding="utf-8").strip()
            except (OSError, ValueError):
                continue
        if not _COMMIT.fullmatch(revision):
            continue
        found = kept / "snapshots" / revision
        if found.is_dir() and complete(found):
            return found
    return None


def has_files(names: list[str]) -> Callable[[Path], bool]:
    return lambda folder: all((folder / name).is_file() for name in names)
