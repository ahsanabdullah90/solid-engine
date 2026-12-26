from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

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
