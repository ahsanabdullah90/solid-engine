"""Reading text from scans and photos, with the best reader this computer has.

Order: Docling (when installed and Local AI is on; graphics card or processor), then
Windows' built-in text reader (Windows 10/11, nothing to download), then the Tesseract
program when installed (common on Linux and macOS). With none of them the file is marked
``waiting_ocr`` and read later, once a reader is available. Everything stays on this computer.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import platform
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image

from app.config import settings
from app.services import model_store
from app.services.extractors import IMAGE_EXTENSIONS
from app.services.hashing import openable_path
from app.services.privacy import detect_sensitivity
from app.services.readers.scan import picture_folder, too_unclear

logger = logging.getLogger("solid_engine.ocr")

# Values stored in Asset.text_source.
SOURCE_FILE = "file"  # the file itself contains text
SOURCE_WAITING = "waiting_ocr"  # needs a reader this computer does not have yet
SOURCE_NO_TEXT = "no_text"  # read, nothing found (a photo without writing)
SOURCE_FAILED = "ocr_failed"  # the reader failed on this file; not retried automatically
SOURCE_UNCLEAR = "ocr_unclear"  # there is writing, read too badly to keep
OCR_READERS = ("docling", "windows_ocr", "tesseract")  # the values a reader stores

MAX_PAGES = 20
MAX_KEPT_CHARS = 32_000
# Starts the kept text when the rest of the file was not read. It keeps the file from the cloud.
SCAN_CUT = "[Only the first part of this file was read.]"
MAX_SIDE = 4000  # larger pages are scaled down; Windows refuses above 10000
MIN_SIDE = 1000  # small screenshots are scaled up so letters are big enough
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class OcrOutcome:
    text: str
    source: str  # a reader's name, SOURCE_NO_TEXT, SOURCE_UNCLEAR or SOURCE_WAITING
    pages: tuple[tuple[int, str], ...] = ()  # the text of each page of a PDF, by page number
    private: bool = False  # something private in all that was read, also what was not kept


class OcrEngine(Protocol):
    name: str
    label: str

    def read(self, images: list[Path], timeout: float | None = None) -> list[str]: ...

    def read_page(self, image: Path, timeout: float) -> tuple[str, list[float] | None]:
        """The text of one page, and how sure the reader is of each word (0 to 100), or
        None when it does not say."""
        ...


# ------------------------------------------------------------------ Windows built-in
_WINDOWS_SCRIPT = r"""
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-WinRt($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $null = $task.Wait(-1)
    $task.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output "NO_ENGINE"; exit 3 }
# Not wrapped in @(): PowerShell 5.1 would turn "[]" into a list holding one empty list.
$paths = Get-Content -LiteralPath '__LIST__' -Raw -Encoding UTF8 | ConvertFrom-Json
$texts = @()
foreach ($p in $paths) {
    $file = Wait-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
    $stream = Wait-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Wait-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $texts += (($result.Lines | ForEach-Object { $_.Text }) -join "`n")
    } finally { $stream.Dispose() }
}
Write-Output (ConvertTo-Json -InputObject @($texts) -Compress)
"""


def _run_windows_script(list_file: Path, timeout: float) -> subprocess.CompletedProcess[bytes]:
    script = _WINDOWS_SCRIPT.replace("__LIST__", str(list_file).replace("'", "''"))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=timeout,
        check=False,
        creationflags=_NO_WINDOW,
    )


class WindowsOcr:
    name = "windows_ocr"
    label = "Windows' built-in text reader"

    def read(self, images: list[Path], timeout: float | None = None) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            list_file = Path(tmp) / "images.json"
            list_file.write_text(json.dumps([str(p) for p in images]), encoding="utf-8")
            proc = _run_windows_script(list_file, timeout=timeout or 60 + 15 * len(images))
        out = proc.stdout.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0 or not out:
            raise RuntimeError(f"Windows OCR failed: {proc.stderr.decode(errors='replace')[-300:]}")
        texts = json.loads(out.splitlines()[-1])
        return [t if isinstance(t, str) else "" for t in texts]

    def read_page(self, image: Path, timeout: float) -> tuple[str, list[float] | None]:
        return self.read([image], timeout)[0], None  # Windows does not say how sure it is


_windows_checked: dict[str, float | bool] = {}


def windows_ocr_available(refresh: bool = False) -> bool:
    """Windows 10/11 with at least one language that includes text recognition.

    Remembered for 10 minutes, so a language added in Windows Settings is found without a restart.
    """
    if platform.system() != "Windows" or not shutil.which("powershell"):
        return False
    if not refresh and _windows_checked and time.monotonic() - float(_windows_checked["at"]) < 600:
        return bool(_windows_checked["ok"])
    with tempfile.TemporaryDirectory() as tmp:
        list_file = Path(tmp) / "images.json"
        list_file.write_text("[]", encoding="utf-8")
        try:
            ok = _run_windows_script(list_file, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    _windows_checked.update(at=time.monotonic(), ok=ok)
    return ok


# ------------------------------------------------------------------ Tesseract program
class TesseractOcr:
    name = "tesseract"
    label = "Tesseract"
    gives_certainty = True

    def read(self, images: list[Path], timeout: float | None = None) -> list[str]:
        texts = []
        for image in images:
            proc = subprocess.run(
                ["tesseract", str(image), "stdout"],
                capture_output=True,
                timeout=timeout or 120,
                check=False,
                creationflags=_NO_WINDOW,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Tesseract failed: {proc.stderr.decode(errors='replace')}")
            texts.append(proc.stdout.decode("utf-8", errors="replace"))
        return texts

    def read_page(self, image: Path, timeout: float) -> tuple[str, list[float] | None]:
        proc = subprocess.run(
            ["tesseract", str(image), "stdout", "tsv"],
            capture_output=True,
            timeout=timeout,
            check=False,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Tesseract failed: {proc.stderr.decode(errors='replace')}")
        lines: dict[tuple[str, ...], list[str]] = {}
        sure: list[float] = []
        for row in proc.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
            cells = row.split("\t")
            if len(cells) < 12 or cells[0] != "5" or not cells[11].strip():
                continue
            lines.setdefault(tuple(cells[1:5]), []).append(cells[11])
            sure.append(float(cells[10]))
        return "\n".join(" ".join(words) for words in lines.values()), sure


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


# ------------------------------------------------------------------ choosing a reader
def docling_usable() -> bool:
    if not settings.enable_local_gpu or importlib.util.find_spec("docling") is None:
        return False
    return model_store.scan_ready()  # without its models: the light reader, never a download


def light_engine() -> OcrEngine | None:
    """The best reader that needs no graphics card or AI add-on."""
    if windows_ocr_available():
        return WindowsOcr()
    if tesseract_available():
        return TesseractOcr()
    return None


def can_read_scans() -> bool:
    return docling_usable() or light_engine() is not None


def _fit(image: Image.Image) -> Image.Image:
    image = image.convert("RGB") if image.mode not in ("RGB", "L") else image
    longest = max(image.size)
    if longest > MAX_SIDE:
        scale = MAX_SIDE / longest
    elif longest < MIN_SIDE:
        scale = min(2.0, MIN_SIDE / max(longest, 1))
    else:
        return image
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.LANCZOS)


def page_images(path: Path) -> list[Image.Image]:
    """The picture on each page of a scan (largest image per page), or the photo itself."""
    return [image for _, image in _numbered_pages(path)]


def _numbered_pages(path: Path) -> list[tuple[int, Image.Image]]:
    """Each picture with the number of its page (1 for a photo)."""
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        with Image.open(path) as img:
            # A TIFF scan holds a page in each frame; another kind of picture is its first.
            count = min(getattr(img, "n_frames", 1), MAX_PAGES) if ext in (".tif", ".tiff") else 1
            found = []
            for frame in range(count):
                img.seek(frame)
                img.load()
                found.append((frame + 1, _fit(img.copy())))
            return found
    if ext != ".pdf":
        return []
    from pypdf import PdfReader

    found = []
    for number, page in enumerate(PdfReader(str(path)).pages[:MAX_PAGES]):
        try:
            pictures = [p.image for p in page.images if p.image is not None]
        except Exception as exc:  # unusual image formats (JBIG2...) cannot be decoded
            logger.debug("Skipping images on page %s of %s: %s", number + 1, path, exc)
            continue
        if pictures:
            found.append((number + 1, _fit(max(pictures, key=lambda p: p.width * p.height))))
    return found


def _marked_cut(text: str) -> str:
    return f"{SCAN_CUT}\n{text}"[:MAX_KEPT_CHARS]


def page_count(path: Path) -> int:
    """The pages of a TIFF or PDF scan; 1 for any other picture."""
    ext = path.suffix.lower()
    if ext in (".tif", ".tiff"):
        with Image.open(path) as img:
            return int(getattr(img, "n_frames", 1))
    if ext != ".pdf":
        return 1
    from pypdf import PdfReader

    return len(PdfReader(str(path)).pages)


def _more_pages(path: Path) -> bool:
    try:
        return page_count(path) > MAX_PAGES
    except Exception:
        return False  # what could not be counted could not be read either


def _is_private(text: str) -> bool:
    """Also with the line breaks taken out: words can be split over two lines."""
    return any(detect_sensitivity("", "", t, False) for t in (text, text.replace("\n", " ")))


def _read_with(engine: OcrEngine, path: Path) -> tuple[list[tuple[int, str]], bool, bool]:
    """The text of each page, whether a page was left out as read too badly, and whether
    anything read, left out or not, is private."""
    pages = _numbered_pages(path)
    if not pages:
        return [], False, False
    with picture_folder() as folder:
        files = []
        for place, (_, image) in enumerate(pages):
            target = folder / f"page{place + 1}.png"
            image.save(target)
            files.append(target)
        if getattr(engine, "gives_certainty", False):
            read = [engine.read_page(file, 120) for file in files]
        else:
            read = [(text, None) for text in engine.read(files)]
    kept: list[tuple[int, str]] = []
    unclear = False
    for (number, _), (text, certainty) in zip(pages, read, strict=True):
        if not text.strip():
            continue
        if too_unclear(certainty):
            unclear = True
        else:
            kept.append((number, text.strip()))
    return kept, unclear, _is_private("\n".join(text for text, _ in read))


async def read_scanned(file_path: str | Path) -> OcrOutcome:
    """Text from a scan or photo, and which reader produced it."""
    path = openable_path(file_path)
    tried = False
    if await asyncio.to_thread(docling_usable):
        from app.workers.gpu_service import gpu_manager

        tried = True
        text = await gpu_manager.run_docling_ocr(path)
        if text.strip():
            private = _is_private(text)  # all of it, before anything is cut off
            if len(text) > MAX_KEPT_CHARS:
                text = _marked_cut(text)
            return OcrOutcome(text, "docling", private=private)
    engine = await asyncio.to_thread(light_engine)
    if engine is None:
        return OcrOutcome("", SOURCE_NO_TEXT if tried else SOURCE_WAITING)
    try:
        pages, unclear, private = await asyncio.to_thread(_read_with, engine, path)
    except Exception as exc:
        logger.warning("%s could not read %s: %s", engine.label, path, exc)
        return OcrOutcome("", SOURCE_FAILED)
    text = "\n\n".join(page for _, page in pages)
    if not text:
        return OcrOutcome("", SOURCE_UNCLEAR if unclear else SOURCE_NO_TEXT, private=private)
    if await asyncio.to_thread(_more_pages, path):
        text = _marked_cut(text)
    numbered = tuple(pages) if path.suffix.lower() == ".pdf" else ()
    return OcrOutcome(text, engine.name, numbered, private)
