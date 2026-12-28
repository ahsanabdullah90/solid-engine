from __future__ import annotations

import logging
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image

from app.config import settings
from app.services.hashing import openable_path

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover
    PdfReader = None

try:
    import docx as python_docx
except ImportError:  # pragma: no cover
    python_docx = None

logger = logging.getLogger("solid_engine.extractors")

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".csv",
    ".tsv",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".env",
    ".log",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".css",
    ".sql",
    ".sh",
    ".ps1",
    ".bat",
    ".go",
    ".rs",
    ".java",
    ".c",
    ".cpp",
    ".h",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
AUDIO_VIDEO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".mkv", ".mov", ".webm"}

MAX_TEXT_CHARS = 32_000
# Pieces of a file's text that are kept (store_text). A file with this many may have more.
MAX_STORED_CHUNKS = 24
PREVIEW_CHARS = 4_000
SPARSE_PDF_THRESHOLD = 80
THUMBNAIL_SIZE = (256, 256)


@dataclass
class ExtractedChunk:
    chunk_index: int
    content: str
    page_number: int | None = None
    heading: str | None = None


@dataclass
class ExtractionResult:
    text: str = ""
    preview: str = ""
    needs_ocr: bool = False
    needs_transcription: bool = False
    thumbnail_path: str | None = None
    metadata: dict = field(default_factory=dict)
    chunks: list[ExtractedChunk] = field(default_factory=list)


_MD_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")


def _split_text_segments(text: str, max_chars: int = 1200, overlap: int = 150) -> list[str]:
    """Split text into bounded overlapping segments without breaking mid-word when avoidable."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    segments: list[str] = []
    start = 0
    step_overlap = max(0, min(overlap, max_chars // 3))
    while start < len(cleaned):
        end = min(len(cleaned), start + max_chars)
        if end < len(cleaned):
            split_at = cleaned.rfind("\n", start + max_chars // 2, end)
            if split_at == -1:
                split_at = cleaned.rfind(" ", start + max_chars // 2, end)
            if split_at > start:
                end = split_at
        part = cleaned[start:end].strip()
        if part:
            segments.append(part)
        if end >= len(cleaned):
            break
        start = max(start + 1, end - step_overlap)
    return segments


def chunk_plain_text(
    text: str, *, max_chars: int = 1200, overlap: int = 150
) -> list[ExtractedChunk]:
    """Chunk plain text into sequentially indexed ExtractedChunk objects."""
    return [
        ExtractedChunk(chunk_index=idx, content=seg)
        for idx, seg in enumerate(_split_text_segments(text, max_chars=max_chars, overlap=overlap))
    ]


def chunk_markdown_text(
    text: str, *, max_chars: int = 1200, overlap: int = 150
) -> list[ExtractedChunk]:
    """Chunk Markdown while tracking the active ATX heading for each section."""
    if not text.strip():
        return []

    sections: list[tuple[str | None, str]] = []
    current_heading: str | None = None
    buf: list[str] = []

    for line in text.splitlines():
        m = _MD_HEADING_RE.match(line)
        if m:
            body = "\n".join(buf).strip()
            if body:
                sections.append((current_heading, body))
            current_heading = m.group(2).strip()[:256]
            buf = [line]
        else:
            buf.append(line)

    tail = "\n".join(buf).strip()
    if tail:
        sections.append((current_heading, tail))

    chunks: list[ExtractedChunk] = []
    for heading, body in sections:
        for seg in _split_text_segments(body, max_chars=max_chars, overlap=overlap):
            chunks.append(
                ExtractedChunk(
                    chunk_index=len(chunks),
                    content=seg,
                    heading=heading,
                )
            )
    return chunks


def chunk_pdf_pages(
    page_texts: list[tuple[int, str]], *, max_chars: int = 1200, overlap: int = 150
) -> list[ExtractedChunk]:
    """Chunk extracted PDF pages while preserving 1-based page numbers and first-line headings."""
    chunks: list[ExtractedChunk] = []
    for page_num, page_text in page_texts:
        cleaned = (page_text or "").strip()
        if not cleaned:
            continue
        first_line = cleaned.splitlines()[0].strip()
        heading = first_line[:120] if 3 <= len(first_line) <= 100 else None
        for seg in _split_text_segments(cleaned, max_chars=max_chars, overlap=overlap):
            chunks.append(
                ExtractedChunk(
                    chunk_index=len(chunks),
                    content=seg,
                    page_number=page_num,
                    heading=heading,
                )
            )
    return chunks


def _generate_thumbnail(file_path: Path, asset_id: str, cache_dir: Path) -> str | None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_path = cache_dir / f"{asset_id}.png"
        if out_path.exists():
            return str(out_path)
        with Image.open(file_path) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail(THUMBNAIL_SIZE)
            rgb.save(out_path, "PNG")
        return str(out_path)
    except Exception as exc:
        logger.debug("Thumbnail generation skipped for %s: %s", file_path, exc)
        return None


def _extract_plain_text(file_path: Path) -> str:
    try:
        with file_path.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(MAX_TEXT_CHARS).strip()
    except OSError:
        return ""


def _extract_pdf_pages(file_path: Path) -> tuple[str, int, list[tuple[int, str]]]:
    if PdfReader is None:
        return "", 0, []
    try:
        reader = PdfReader(str(file_path))
        chunks: list[str] = []
        page_texts: list[tuple[int, str]] = []
        total_len = 0
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                chunks.append(page_text)
                page_texts.append((idx, page_text))
                total_len += len(page_text)
                if total_len >= MAX_TEXT_CHARS:
                    break
        return "\n\n".join(chunks)[:MAX_TEXT_CHARS], len(reader.pages), page_texts
    except Exception as exc:
        logger.warning("Fast PDF extraction failed for %s: %s", file_path, exc)
        return "", 0, []


def _extract_pdf_fast(file_path: Path) -> tuple[str, int]:
    text, count, _pages = _extract_pdf_pages(file_path)
    return text, count


def _extract_docx(file_path: Path) -> str:
    if python_docx is None:
        return ""
    try:
        doc = python_docx.Document(str(file_path))
        parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts)[:MAX_TEXT_CHARS]
    except Exception as exc:
        logger.warning("DOCX extraction failed for %s: %s", file_path, exc)
        return ""


def extract_content_cpu(
    file_path: str | Path,
    *,
    asset_id: str,
    thumbnail_cache_dir: str | Path | None = None,
) -> ExtractionResult:
    """CPU-first extraction that only flags GPU OCR or Whisper when genuinely needed."""
    path = openable_path(file_path)
    ext = path.suffix.lower()
    cache_dir = (
        Path(thumbnail_cache_dir)
        if thumbnail_cache_dir is not None
        else Path(settings.thumbnail_cache_dir)
    )

    if ext in TEXT_EXTENSIONS:
        text = _extract_plain_text(path)
        chunks = (
            chunk_markdown_text(text) if ext in {".md", ".markdown"} else chunk_plain_text(text)
        )
        return ExtractionResult(text=text, preview=text[:PREVIEW_CHARS], chunks=chunks)

    if ext == ".pdf":
        text, pages, page_texts = _extract_pdf_pages(path)
        needs_ocr = len(text.strip()) < SPARSE_PDF_THRESHOLD
        return ExtractionResult(
            text=text,
            preview=text[:PREVIEW_CHARS],
            needs_ocr=needs_ocr,
            metadata={"pages": pages},
            chunks=chunk_pdf_pages(page_texts),
        )

    if ext == ".docx":
        text = _extract_docx(path)
        return ExtractionResult(
            text=text, preview=text[:PREVIEW_CHARS], chunks=chunk_plain_text(text)
        )

    if ext in IMAGE_EXTENSIONS:
        thumb = _generate_thumbnail(path, asset_id, cache_dir)
        meta: dict = {}
        try:
            with Image.open(path) as img:
                meta["width"], meta["height"] = img.size
                meta["format"] = img.format
        except Exception as exc:
            logger.debug("Image metadata read skipped for %s: %s", path, exc)
        return ExtractionResult(
            text="",
            preview="",
            needs_ocr=True,  # Scanned receipts/screenshots benefit from local OCR
            thumbnail_path=thumb,
            metadata=meta,
        )

    if ext in AUDIO_VIDEO_EXTENSIONS:
        return ExtractionResult(needs_transcription=True)

    # Unsupported binaries (archives, installers, etc.): embed filename + path metadata only
    fallback = f"File: {path.name} (extension: {ext or 'none'})"
    return ExtractionResult(text=fallback, preview=fallback)


# ------------------------------------------------------------------ what the readers skip
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# Folders inside a Word file whose content the reader never looks at.
_WORD_TEXT = (f"{_WORD}t", f"{_WORD}delText")
_UNREAD_IN_DOCX = ("word/media/", "word/embeddings/", "word/charts/", "word/diagrams/")


def unread_parts(
    file_path: str | Path, *, scanned: bool = False, page_limit: int | None = None
) -> str | None:
    """What of a PDF, Word file or picture the readers skip, in plain words; None if nothing.

    For a check that must know the whole file was read, such as before an upload. A file that
    cannot be looked into counts as not read. ``scanned``: its text came from an OCR reader,
    which reads at most ``page_limit`` pages.
    """
    path = openable_path(file_path)
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            return _unread_in_pdf(path, scanned, page_limit)
        if ext == ".docx":
            return _unread_in_docx(path)
        if ext in IMAGE_EXTENSIONS:
            with Image.open(path) as img:
                if getattr(img, "n_frames", 1) > 1:
                    return "only the first picture in it was read"
    except Exception as exc:
        logger.warning("Could not look into %s: %s", path, exc)
        return "it could not be checked"
    return None


def _unread_in_pdf(path: Path, scanned: bool, page_limit: int | None) -> str | None:
    if PdfReader is None:
        return "it could not be checked"
    reader = PdfReader(str(path))
    if reader.attachments:
        return "files attached inside it are not read"
    if reader.get_fields():
        return "what is filled into its form is not read"
    if scanned and page_limit is not None and len(reader.pages) > page_limit:
        return f"only its first {page_limit} pages were read"
    for page in reader.pages:
        notes = page.get("/Annots") or []
        if any(note.get_object().get("/Subtype") != "/Link" for note in notes):
            return "comments and notes on its pages are not read"
        typed = bool((page.extract_text() or "").strip())
        pictures = len(page.images)
        if not scanned:
            if pictures:
                return "pictures on its pages are not read"
            if not typed:
                return "a page without typed text was not read"
        elif typed or pictures != 1:
            return "not everything on its scanned pages was read"
        elif page.images[0].image is None:  # a picture the reader cannot open raises here
            return "a scanned page could not be opened"
    return None


def _unread_in_docx(path: Path) -> str | None:
    """Anything but body paragraphs and table cells: headers, text boxes, notes, pictures."""
    read = "".join(_extract_docx(path).split())
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if any(name.startswith(_UNREAD_IN_DOCX) for name in names):
            return "pictures, charts or files inside it are not read"
        if any(n.startswith("word/") and not n.endswith((".xml", ".rels", "/")) for n in names):
            return "files inside it are not read"
        for name in names:
            if not (name.startswith("word/") and name.endswith(".xml")):
                continue
            for paragraph in ElementTree.fromstring(archive.read(name)).iter(f"{_WORD}p"):
                written = "".join(
                    node.text or "" for node in paragraph.iter() if node.tag in _WORD_TEXT
                )
                if "".join(written.split()) not in read:
                    return "headers, text boxes, notes or other parts of it are not read"
    return None
