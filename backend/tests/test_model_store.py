"""The GPU add-on's models are downloaded by Install only; reading and searching load from disk."""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from app.config import models_hub_dir, settings
from app.modules.system_check import addons
from app.services import embeddings, model_store, ocr
from app.workers import gpu_service

choose = embeddings._choose  # the real one: conftest replaces it for other tests

LAYOUT = "docling-project--docling-layout-heron"
TABLES = "docling-project--docling-models"
ONNX = [
    "PP-OCRv6_det_small.onnx",
    "PP-OCRv6_rec_small.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
]


def _files(folder: Path, *names: str) -> Path:
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x")
    return folder


@pytest.fixture
def pc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A made-up computer: which models are cached, and which libraries are installed."""
    package = tmp_path / "rapidocr"
    installed = {"onnxruntime", "rapidocr", "docling", "sentence_transformers"}
    monkeypatch.setattr(settings, "models_dir", str(tmp_path / "models"))
    monkeypatch.setattr(settings, "embedding_model", "BAAI/bge-m3")
    monkeypatch.setattr(settings, "enable_local_gpu", True)

    def snapshot_download(repo: str, **_: Any) -> str:
        raise AssertionError("only Install may download, and looking does not ask the library")

    hub = ModuleType("huggingface_hub")
    hub.snapshot_download = snapshot_download  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)

    def find_spec(name: str, *_: Any) -> Any:
        if name not in installed:
            return None
        return SimpleNamespace(origin=str(package / "__init__.py"))

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)

    def add(repo: str, *names: str) -> None:
        """A download from before versions were pinned, laid out as the library leaves it."""
        kept = models_hub_dir() / f"models--{repo.replace('/', '--')}"
        _files(kept / "snapshots" / ("0" * 40), *names)
        _files(kept, "refs/main")
        (kept / "refs" / "main").write_text("0" * 40, encoding="utf-8")

    def earlier_scan_download() -> None:
        add("docling-project/docling-layout-heron", "model.safetensors", "config.json")
        add("docling-project/docling-models", "model_artifacts/tableformer/fast/t.safetensors")
        _files(package / "models", *ONNX)

    return SimpleNamespace(
        add=add,
        package=package / "models",
        installed=installed,
        earlier_scan_download=earlier_scan_download,
    )


def _whole_search_model(pc: SimpleNamespace) -> None:
    pc.add(
        "BAAI/bge-m3",
        "config.json",
        "tokenizer_config.json",
        "modules.json",
        "1_Pooling/config.json",
        "tokenizer.json",
        "sentence_bert_config.json",
        "pytorch_model.bin",
    )


def test_a_search_model_downloaded_in_part_counts_as_missing(pc: SimpleNamespace) -> None:
    assert not model_store.search_ready()
    pc.add("BAAI/bge-m3", "config.json", "tokenizer_config.json", "pytorch_model.bin")
    assert not model_store.search_ready()
    _whole_search_model(pc)
    assert model_store.search_ready()


def test_scan_models_an_earlier_version_fetched_are_used_without_a_download(
    pc: SimpleNamespace,
) -> None:
    assert not model_store.scan_ready()
    pc.earlier_scan_download()

    assert model_store.scan_ready()
    model_store.prepare_scan_models()

    folder = model_store.scan_folder()
    assert (folder / LAYOUT / "model.safetensors").is_file()
    assert (folder / TABLES / "model_artifacts/tableformer/fast/t.safetensors").is_file()
    assert model_store.scan_ready()


def test_the_text_reading_files_match_the_engine_that_is_installed(pc: SimpleNamespace) -> None:
    torch = ["PP-OCRv6_det_small.pth", "PP-OCRv6_rec_small.pth", "ch_cls_mobile.pth"]
    _files(pc.package, *ONNX, *torch)

    found = model_store.ocr_files()
    assert found and found[0] == "onnxruntime"
    assert found[1]["det_model_path"].endswith("PP-OCRv6_det_small.onnx")

    pc.installed.discard("onnxruntime")
    assert model_store.ocr_files() is None  # the other engine needs its character list too
    _files(pc.package, "ppocr_keys.txt")
    found = model_store.ocr_files()
    assert found and found[0] == "torch" and found[1]["rec_keys_path"].endswith("ppocr_keys.txt")


def test_without_models_neither_is_chosen(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embeddings, "_cuda_ready", lambda: True)
    monkeypatch.setattr(embeddings, "small_model_ready", lambda: False)

    assert not ocr.docling_usable()
    assert choose() is None

    _whole_search_model(pc)
    pc.earlier_scan_download()
    assert ocr.docling_usable()
    assert choose() == embeddings.GPU_MODEL


async def test_the_search_model_loads_from_this_computer_only(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[dict[str, Any]] = []

    class Model:
        def __init__(self, name: str, **kwargs: Any) -> None:
            made.append(kwargs)

        def encode(self, texts: list[str], **_: Any) -> list[Any]:
            return [SimpleNamespace(tolist=lambda: [1.0]) for _ in texts]

    library = ModuleType("sentence_transformers")
    library.SentenceTransformer = Model  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", library)
    manager = gpu_service.LocalGpuManager()

    assert await manager.embed_texts(["words"]) == []  # missing: nothing is tried
    assert made == []

    _whole_search_model(pc)
    assert await manager.embed_texts(["words"]) == [[1.0]]
    assert made[0]["local_files_only"] is True


def test_docling_is_pointed_at_the_models_on_this_computer(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: dict[str, Any] = {}

    def keep(name: str) -> Any:
        return lambda **kwargs: made.setdefault(name, kwargs)

    modules = {
        "docling": {},
        "docling.datamodel": {},
        "docling.datamodel.base_models": {"InputFormat": SimpleNamespace(PDF="pdf", IMAGE="image")},
        "docling.datamodel.pipeline_options": {
            "PdfPipelineOptions": keep("pipeline"),
            "RapidOcrOptions": keep("reader"),
        },
        "docling.document_converter": {
            "DocumentConverter": keep("converter"),
            "ImageFormatOption": keep("image"),
            "PdfFormatOption": keep("pdf"),
        },
    }
    for name, contents in modules.items():
        module = ModuleType(name)
        module.__dict__.update(contents)
        monkeypatch.setitem(sys.modules, name, module)
    pc.earlier_scan_download()

    gpu_service._scan_converter()

    assert made["pipeline"]["artifacts_path"] == str(model_store.scan_folder())
    assert made["reader"]["backend"] == "onnxruntime"
    assert Path(made["reader"]["rec_model_path"]).is_file()
    assert set(made["converter"]["format_options"]) == {"pdf", "image"}


class _Process:
    """A download that goes on until it is told otherwise."""

    def __init__(self, returncode: int | None) -> None:
        self.returncode, self.killed = returncode, False

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.killed, self.returncode = True, -9

    def wait(self) -> None:
        pass


def test_stop_ends_a_model_download_at_once(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _Process(None)
    monkeypatch.setattr(addons.subprocess, "Popen", lambda *a, **k: process)
    stop, steps = threading.Event(), []

    def step(text: str) -> None:
        steps.append(text)
        stop.set()  # the owner presses Stop after seeing the progress

    with pytest.raises(addons.Stopped):
        addons._download_models("search", "the model", 2300, step, stop)

    assert process.killed
    assert steps == ["Downloading the model: 0 of about 2300 MB"]


def test_a_failed_model_download_says_so(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(addons.subprocess, "Popen", lambda *a, **k: _Process(1))

    with pytest.raises(RuntimeError, match="did not finish"):
        addons._download_models("scan", "the models", 750, lambda _: None, threading.Event())


def test_after_stop_no_further_part_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    stop = threading.Event()

    def first() -> None:
        ran.append("first")
        stop.set()

    parts = [
        addons.Part("one", 1, lambda: False, first),
        addons.Part("two", 1, lambda: False, lambda: ran.append("second")),
    ]
    monkeypatch.setattr(addons, "_parts", lambda _: parts)
    monkeypatch.setitem(addons._stops, "gpu", stop)

    with pytest.raises(addons.Stopped):
        addons._install("gpu", lambda _: None)

    assert ran == ["first"]


def test_an_installed_add_on_without_models_says_so(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(addons, "_cuda_torch_ready", lambda: True)
    monkeypatch.setattr(addons, "_gpu_extras_ready", lambda: True)

    before = addons.describe("gpu")
    assert before["note"] == "Models missing, press Install."
    assert before["download_mb"] == model_store.SEARCH_MB + model_store.SCAN_MB

    _whole_search_model(pc)
    pc.earlier_scan_download()
    after = addons.describe("gpu")
    assert after["ready"] and after["note"] is None


def test_stop_only_asks_and_a_finished_install_stays_finished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(addons, "_parts", lambda _: [])
    monkeypatch.setitem(addons._stops, "gpu", threading.Event())
    monkeypatch.setitem(addons._state, "gpu", {"state": "installing", "step": "x", "error": None})

    assert addons.stop_install("gpu")["step"].startswith("Stopping...")
    assert addons._state["gpu"]["step"] == "x"  # only describe() says so

    # The install ends between the Stop click and the next question: it stays done.
    addons._state["gpu"] = {"state": "done", "step": "Installed.", "error": None}
    assert addons.describe("gpu")["state"] == "done"
    assert addons.describe("gpu")["step"] == "Installed."


def test_missing_scan_models_are_not_marked_as_there(pc: SimpleNamespace) -> None:
    with pytest.raises(model_store.ModelsMissing):
        model_store.prepare_scan_models()

    assert not (model_store.scan_folder() / ".complete").exists()
    assert not model_store.scan_ready()


def test_nothing_is_downloaded_when_the_models_would_not_fit(
    pc: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []
    parts = [
        addons.Part("packages", 350, lambda: False, lambda: ran.append("packages")),
        addons.Part("model", 2300, lambda: False, ran.append, progress=True, model="search"),
    ]
    monkeypatch.setattr(addons, "_parts", lambda _: parts)
    monkeypatch.setitem(addons._stops, "gpu", threading.Event())
    monkeypatch.setattr(addons.shutil, "disk_usage", lambda _: SimpleNamespace(free=1_000_000_000))

    with pytest.raises(RuntimeError, match="about 2300 MB is still to come and 1000 MB is free"):
        addons._install("gpu", lambda _: None)

    assert ran == []


def test_a_scan_download_cut_off_is_not_used(pc: SimpleNamespace) -> None:
    pc.earlier_scan_download()
    _files(models_hub_dir() / f"models--{TABLES}" / "blobs", "abc.incomplete")

    assert not model_store.scan_ready()
