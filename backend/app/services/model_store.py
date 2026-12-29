"""The GPU add-on's models (search by meaning with BGE-M3, scan reading with Docling).

Only Install fetches them, in a process of its own so it can be stopped
(`python -m app.services.model_store search|scan`). Reading and searching load from this
computer's disk and never download: a missing model means "press Install".
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import shutil
import sys
from pathlib import Path

from app.config import models_hub_dir, settings

SEARCH_MB = 2300
SCAN_MB = 750
DEFAULT_SEARCH_MODEL = "BAAI/bge-m3"
# Other copies of the same weights, pictures and parts the app does not use.
_SEARCH_SKIP = ["onnx/*", "openvino/*", "imgs/*", "*.jpg", "*.h5", "*.msgpack"]
_SEARCH_SKIP += ["colbert_linear.pt", "sparse_linear.pt"]
_LAYOUT = ("docling-project/docling-layout-heron", "main")
_TABLES = ("docling-project/docling-models", "v2.3.0")
_COMPLETE = ".complete"  # written when every scan model is in the app's folder


class ModelsMissing(RuntimeError):
    """A model of the GPU add-on is not on this computer. Only Install downloads it."""


def _snapshot(repo: str, revision: str) -> Path | None:
    """The folder of a model already on this computer. Never touches the network."""
    try:
        from huggingface_hub import snapshot_download

        found = snapshot_download(
            repo, revision=revision, cache_dir=models_hub_dir(), local_files_only=True
        )
    except Exception:  # not installed, or not downloaded
        return None
    return Path(found)


def search_ready() -> bool:
    """The large search model is on this computer, whole."""
    model = settings.embedding_model
    if Path(model).is_dir():
        return True
    folder = _snapshot(model, "main")
    if folder is None:
        return False
    needed = ["config.json", "tokenizer_config.json"]
    if model == DEFAULT_SEARCH_MODEL:  # without these it would load, and quietly differ
        needed += ["modules.json", "1_Pooling/config.json"]
        needed += ["tokenizer.json", "sentence_bert_config.json"]  # the second: the length limit
    weights = ("pytorch_model.bin", "model.safetensors")
    return all((folder / n).is_file() for n in needed) and any(
        (folder / n).is_file() for n in weights
    )


def scan_folder() -> Path:
    return Path(settings.models_dir) / "docling"


def _scan_repos() -> list[tuple[str, str]]:
    try:
        options = importlib.import_module("docling.datamodel.pipeline_options")
        spec = options.LayoutObjectDetectionOptions().model_spec
        return [(spec.repo_id, spec.revision or "main"), _TABLES]
    except (ImportError, AttributeError):
        return [_LAYOUT, _TABLES]


def _earlier_downloads() -> list[tuple[str, Path]] | None:
    """The layout and table models an earlier version fetched while reading, if all are here."""
    found = []
    for repo, revision in _scan_repos():
        folder = _snapshot(repo, revision)
        if folder is None or not any(folder.rglob("*.safetensors")):
            return None
        found.append((repo.replace("/", "--"), folder))
    return found


def _ocr_in(folder: Path) -> tuple[str, dict[str, str]] | None:
    """The text-reading files in one folder: which engine runs them, and their paths."""
    engines = [("torch", "pth")]
    if importlib.util.find_spec("onnxruntime") is not None:
        engines.insert(0, ("onnxruntime", "onnx"))
    for backend, ext in engines:
        paths: dict[str, str] = {}
        for part in ("det", "cls", "rec"):
            found = sorted(folder.glob(f"*{part}*.{ext}"), key=lambda p: ("v6" in p.name, p.name))
            if found:
                paths[f"{part}_model_path"] = str(found[-1])
        if backend == "torch":
            keys = sorted(folder.glob("*.txt"))
            if keys:
                paths["rec_keys_path"] = str(keys[-1])
        if len(paths) == (4 if backend == "torch" else 3):
            return backend, paths
    return None


def _package_ocr_folder() -> Path | None:
    spec = importlib.util.find_spec("rapidocr")
    return Path(spec.origin).parent / "models" if spec and spec.origin else None


def ocr_files() -> tuple[str, dict[str, str]] | None:
    """The text-reading files on this computer: the app's own, else those in the package."""
    if (scan_folder() / _COMPLETE).is_file():
        own = _ocr_in(scan_folder() / "RapidOcr")
        if own:
            return own
    package = _package_ocr_folder()
    return _ocr_in(package) if package else None


def scan_ready() -> bool:
    """Everything scan reading loads is on this computer."""
    importlib.invalidate_caches()  # the add-on may have been installed while the app runs
    present = (scan_folder() / _COMPLETE).is_file() or _earlier_downloads() is not None
    return present and ocr_files() is not None


def prepare_scan_models() -> None:
    """Before loading: copy models an earlier version fetched into the app's folder (no download)."""
    folder = scan_folder()
    if (folder / _COMPLETE).is_file():
        return
    earlier = _earlier_downloads()
    if earlier is None:
        raise ModelsMissing("The scan-reading models are missing: press Install for the add-on.")
    for name, source in earlier:
        shutil.copytree(source, folder / name, dirs_exist_ok=True)
    (folder / _COMPLETE).write_text("", encoding="utf-8")


def downloaded_mb(which: str) -> int:
    """How much of a download is on disk, unfinished files included."""
    if which == "scan":
        folder = scan_folder()
    else:
        folder = models_hub_dir() / f"models--{settings.embedding_model.replace('/', '--')}"
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        except OSError:  # renamed while we looked
            continue
    return total // 1_000_000


def fetch(which: str) -> None:
    """Download one set of models. Install only."""
    if which == "search":
        from huggingface_hub import snapshot_download

        snapshot_download(
            settings.embedding_model, cache_dir=models_hub_dir(), ignore_patterns=_SEARCH_SKIP
        )
        return
    downloader = importlib.import_module("docling.utils.model_downloader")
    folder = scan_folder()
    wanted = {
        "with_layout": True,
        "with_tableformer": True,
        "with_code_formula": False,
        "with_picture_classifier": False,
        "with_form_field_classifier": False,
        "with_rapidocr": False,
    }
    known = inspect.signature(downloader.download_models).parameters
    downloader.download_models(output_dir=folder, **{k: v for k, v in wanted.items() if k in known})
    package = _package_ocr_folder()
    if package is None or _ocr_in(package) is None:  # the package did not bring its own
        ocr = importlib.import_module("docling.models.stages.ocr.rapid_ocr_model")
        backend = "onnxruntime" if importlib.util.find_spec("onnxruntime") else "torch"
        ocr.RapidOcrModel.download_models(backend, local_dir=folder / "RapidOcr", force=True)
    (folder / _COMPLETE).write_text("", encoding="utf-8")


if __name__ == "__main__":
    fetch(sys.argv[1])
