"""Every model download asks for one exact version; a copy an earlier version fetched still loads."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.config import settings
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
    """A made-up model cache: ``copies[repo, revision]``; ``asked`` lists the downloads."""
    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models"))
    monkeypatch.setattr(settings, "embedding_model", model_pins.SEARCH.repo)
    library: Any = ModuleType("huggingface_hub")
    library.copies, library.asked = {}, []

    def snapshot_download(
        repo: str, *, revision: str | None = None, local_files_only: bool = False, **_: Any
    ) -> str:
        if not local_files_only:
            library.asked.append((repo, revision))
            return str(tmp_path)
        if (repo, revision) not in library.copies:
            raise OSError("not downloaded")
        return str(library.copies[repo, revision])

    library.snapshot_download = snapshot_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", library)
    return library


def _speech_copy(folder: Path, names: list[str]) -> Path:
    folder.mkdir()
    for name in names:
        (folder / name).write_bytes(b"x")
    return folder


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


def test_the_pinned_copy_is_used_and_else_the_one_from_before(hub: Any, tmp_path: Path) -> None:
    pin = model_pins.SPEECH["base"]
    assert transcription.model_folder("base") is None

    before = _speech_copy(tmp_path / "before", transcription.MODEL_FILES)
    hub.copies[pin.repo, "main"] = before
    assert transcription.model_folder("base") == before  # downloaded before pinning: kept

    hub.copies[pin.repo, pin.commit] = _speech_copy(tmp_path / "half", ["config.json"])
    assert transcription.model_folder("base") == before  # the pinned download stopped half way

    pinned = _speech_copy(tmp_path / "pinned", transcription.MODEL_FILES)
    hub.copies[pin.repo, pin.commit] = pinned
    assert transcription.model_folder("base") == pinned
    assert hub.asked == []  # looking never downloads


def test_a_search_model_named_by_the_owner_is_not_pinned(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "embedding_model", "someone/other-model")

    model_store.fetch("search")

    assert hub.asked == [("someone/other-model", None)]
