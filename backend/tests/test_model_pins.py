"""Every model download asks for one exact version; a copy an earlier version fetched still loads."""

from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.config import models_hub_dir, settings
from app.services import embeddings, model_pins, model_store, transcription

PINS = [
    model_pins.SEARCH,
    model_pins.SEARCH_SMALL,
    model_pins.SCAN_LAYOUT,
    model_pins.SCAN_TABLES,
    *model_pins.SPEECH.values(),
]


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """A made-up model library; ``asked`` lists the downloads."""
    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models"))
    monkeypatch.setattr(settings, "embedding_model", model_pins.SEARCH.repo)
    library: Any = ModuleType("huggingface_hub")
    library.asked = []

    def snapshot_download(
        repo: str, *, revision: str | None = None, local_files_only: bool = False, **_: Any
    ) -> str:
        assert not local_files_only, "looking for a copy does not ask the library"
        library.asked.append((repo, revision))
        return str(tmp_path)

    library.snapshot_download = snapshot_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", library)
    return library


def _cached(repo: str, commit: str, names: list[str]) -> Path:
    """A copy of one version, laid out as the model library leaves it in the app's models."""
    folder = models_hub_dir() / f"models--{repo.replace('/', '--')}" / "snapshots" / commit
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x")
    return folder


def _branch(repo: str, text: str) -> None:
    ref = models_hub_dir() / f"models--{repo.replace('/', '--')}" / "refs" / "main"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_text(text, encoding="utf-8")


def test_every_pin_names_one_commit() -> None:
    for pin in PINS:
        assert re.fullmatch(r"[0-9a-f]{40}", pin.commit), pin.repo
        assert pin.mb > 0
    assert len({pin.repo for pin in PINS}) == len(PINS)


def test_install_asks_for_the_pinned_versions_only(
    hub: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The text-reading package brought its files; a real download makes the models folder.
    monkeypatch.setattr(model_store, "_package_ocr_folder", lambda: tmp_path)
    monkeypatch.setattr(model_store, "_ocr_in", lambda _: ("onnxruntime", {}))
    model_store.scan_folder().mkdir(parents=True)

    model_store.fetch("search")
    model_store.fetch("scan")
    embeddings.download_small_model()
    for size in model_pins.SPEECH:
        transcription.download_model(size)

    assert sorted(hub.asked) == sorted((pin.repo, pin.commit) for pin in PINS)


def test_the_pinned_copy_is_used_and_else_the_one_from_before(hub: Any) -> None:
    pin = model_pins.SPEECH["base"]
    assert transcription.model_folder("base") is None

    before = _cached(pin.repo, "0" * 40, transcription.MODEL_FILES)
    assert transcription.model_folder("base") is None  # nothing names it yet
    _branch(pin.repo, "0" * 40)
    assert transcription.model_folder("base") == before  # downloaded before pinning: kept

    _cached(pin.repo, pin.commit, ["config.json"])
    assert transcription.model_folder("base") == before  # the pinned download stopped half way

    pinned = _cached(pin.repo, pin.commit, transcription.MODEL_FILES)
    assert transcription.model_folder("base") == pinned
    assert hub.asked == []  # looking never downloads


@pytest.mark.parametrize("text", ["", "main", "../../../elsewhere"])
def test_a_branch_file_that_names_no_commit_is_not_followed(hub: Any, text: str) -> None:
    pin = model_pins.SPEECH["base"]
    _cached(pin.repo, "0" * 40, transcription.MODEL_FILES)
    _branch(pin.repo, text)

    assert transcription.model_folder("base") is None


@pytest.mark.parametrize("part", ["search", "speech"])
def test_a_download_of_only_the_wanted_files_is_found_with_the_real_library(
    part: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The library keeps the repository's whole file list beside what it downloaded."""
    library = pytest.importorskip("huggingface_hub")
    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models"))
    monkeypatch.setattr(embeddings, "runtime_ready", lambda: True)
    pin, names = {
        "search": (model_pins.SEARCH_SMALL, embeddings.SMALL_FILES),
        "speech": (model_pins.SPEECH["base"], transcription.MODEL_FILES),
    }[part]
    folder = _cached(pin.repo, pin.commit, names)
    listed = [*names, "onnx/model.onnx", "README.md"]  # the last two were not asked for
    cache = importlib.import_module("huggingface_hub._tree_cache")
    entry = cache.TreeCacheEntry(size=1, blob_id="0" * 40)
    cache.write_tree_cache(str(folder.parents[1]), pin.commit, dict.fromkeys(listed, entry))
    # The library itself calls this copy unfinished: the app must not take its word.
    with pytest.raises(Exception, match=r"(?i)incomplete|missing|cannot find"):
        library.snapshot_download(
            pin.repo,
            revision=pin.commit,
            cache_dir=models_hub_dir(),
            local_files_only=True,
        )

    if part == "search":
        assert embeddings.small_model_ready()
    else:
        assert transcription.model_ready("base")


def test_a_search_model_named_by_the_owner_is_not_pinned(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "embedding_model", "someone/other-model")

    model_store.fetch("search")

    assert hub.asked == [("someone/other-model", None)]
