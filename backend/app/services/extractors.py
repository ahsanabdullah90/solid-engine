from __future__ import annotations

import logging
import re
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree

from PIL import Image

from app.config import settings
from app.services.hashing import openable_path

try:
    from pypdf import PdfReader
    from pypdf.generic import IndirectObject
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


# The most pieces of one file's text that are stored.
STORED_CHUNKS = 24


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


def stored_thumbnail(recorded: str | None) -> Path | None:
    """The thumbnail a record names, or None.

    It is looked for by its file name in today's thumbnail folder, which may have moved since the
    record was written, and then where the record says.
    """
    if not recorded:
        return None
    then = Path(recorded)
    now = Path(settings.thumbnail_cache_dir).expanduser() / then.name
    return next((path for path in (now, then) if path.is_file()), None)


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
# The limits of looking into a file at upload time; past one, it counts as not read.
MAX_CHECK_BYTES = 25 * 1024**2
MAX_CHECK_PAGES = 200
CHECK_SECONDS = 30.0

_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# The parts of a Word file that are body text, tables or their formatting.
_DOCX_READ = {
    "[Content_Types].xml",
    "docProps/app.xml",
    "docProps/core.xml",
    "docProps/custom.xml",
    "word/document.xml",
    "word/styles.xml",
    "word/stylesWithEffects.xml",
    "word/settings.xml",
    "word/fontTable.xml",
    "word/webSettings.xml",
    "word/numbering.xml",
}
# Parts that may only be there when they hold nothing: the reader skips them.
_DOCX_SKIPPED = (
    (re.compile(r"word/header\d*\.xml"), "the header was not read"),
    (re.compile(r"word/footer\d*\.xml"), "the footer was not read"),
    (re.compile(r"word/(footnotes|endnotes)\.xml"), "the footnotes were not read"),
    (re.compile(r"word/comments\w*\.xml"), "the comments were not read"),
)
_DOCX_BODY_SKIPPED = (
    (("txbxContent",), "a text box was not read"),
    (("object",), "an embedded object was not read"),
    (("drawing", "pict"), "a picture or drawing in it was not read"),
    (("del", "ins", "moveFrom", "moveTo"), "its tracked changes were not read"),
    (("altChunk",), "a part inserted from another file was not read"),
)


def unread_parts(file_path: str | Path) -> str | None:
    """What of a PDF, Word file or picture the readers skip, in plain words; None if nothing.

    For a check that must know the whole file was read, such as before an upload: a file goes
    only when all of it was read. One that is damaged, locked, too large or cannot be looked
    into counts as not read. The words never carry anything from inside the file.
    """
    path = openable_path(file_path)
    ext = path.suffix.lower()
    if ext not in (".pdf", ".docx") and ext not in IMAGE_EXTENSIONS:
        return None  # nothing to look into: the stored facts decide
    try:
        if path.stat().st_size > MAX_CHECK_BYTES:
            return "it is too large to check"
        if ext == ".pdf":
            return _unread_in_pdf(path, time.monotonic() + CHECK_SECONDS)
        if ext == ".docx":
            return _unread_in_docx(path)
        if ext in IMAGE_EXTENSIONS:
            with Image.open(path) as img:
                if getattr(img, "n_frames", 1) > 1:
                    return "only the first picture in it was read"
    except TimeoutError:
        return "checking it took too long"
    except Exception as exc:
        logger.warning("Could not look into %s: %s", path, type(exc).__name__)
        return "it could not be opened to check it (damaged or protected)"
    return None


def _unread_in_pdf(path: Path, deadline: float) -> str | None:
    if PdfReader is None:
        return "it could not be checked"
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        return "it is locked with a password"
    if _may_hold_an_earlier_version(path.read_bytes()):
        return "it may still hold an earlier version"
    if len(reader.pages) > MAX_CHECK_PAGES:
        return "it has too many pages to check"
    if reader.attachments:
        return "files attached to it were not read"
    if reader.get_fields():
        return "what is filled into its form was not read"
    for number, page in enumerate(reader.pages, start=1):
        if time.monotonic() > deadline:
            return "checking it took too long"
        notes = page.get("/Annots") or []
        if any(note.get_object().get("/Subtype") != "/Link" for note in notes):
            return f"the notes on page {number} were not read"
        if len(page.images):
            return f"a picture on page {number} was not read"
        if not (page.extract_text() or "").strip():
            return f"page {number} has no readable text"
    for entry in _pdf_entries(reader, deadline):
        if "/JS" in entry or ("/S" in entry and entry["/S"] == "/JavaScript"):
            return "it holds a script"
    return None


# Entries of a PDF that carry words or addresses without being part of the page text.
_PDF_WORDS = ("/URI", "/Base", "/F", "/UF", "/Contents", "/Alt", "/ActualText")


def _pdf_entries(reader: Any, deadline: float) -> Iterator[Any]:
    """Every dictionary a PDF holds: pages, links, actions, name lists and the rest."""
    seen: set[tuple[int, int]] = set()
    pending: list[Any] = [reader.root_object]
    while pending:
        if time.monotonic() > deadline:
            raise TimeoutError
        item = pending.pop()
        if isinstance(item, IndirectObject):
            if (item.idnum, item.generation) in seen:
                continue
            seen.add((item.idnum, item.generation))
            item = item.get_object()
        if isinstance(item, dict):
            yield item
            pending += item.values()
        elif isinstance(item, list):
            pending += item


def _may_hold_an_earlier_version(data: bytes) -> bool:
    """A PDF saved by adding changes at its end keeps what was there before.

    Each save leaves an end mark. One made for fast web view has two without any change; its
    stated length then still is the length of the file.
    """
    marks = [found.end() for found in re.finditer(rb"%%EOF", data)]
    if not marks or data[marks[-1] :].strip(b"\x00\t\n\x0c\r "):
        return True
    if b"/Linearized" not in data[:1024]:
        return len(marks) != 1
    length = re.search(rb"/L\s+(\d+)", data[:1024])
    return len(marks) > 2 or length is None or int(length.group(1)) != len(data)


def words_outside_text(file_path: str | Path) -> str:
    """The words a file carries beside its text, which go wherever the file goes.

    PDF properties, bookmarks and link addresses; a Word file's properties, link addresses,
    field codes, names and variables; a picture's own notes. Raises when the file cannot be
    looked into.
    """
    path = openable_path(file_path)
    ext = path.suffix.lower()
    found: list[str] = []
    if ext == ".pdf" and PdfReader is not None:
        reader = PdfReader(str(path))
        for key, value in (reader.metadata or {}).items():
            found += [str(key), str(value.get_object())]
        xmp = reader.root_object.get("/Metadata")
        if xmp is not None:
            found.append(_as_words(xmp.get_object().get_data()))
        pending: list[Any] = list(reader.outline)
        while pending:  # bookmarks, nested as deep as they go
            entry = pending.pop()
            if isinstance(entry, list):
                pending += entry
            else:
                found.append(str(entry.title))
        for item in _pdf_entries(reader, time.monotonic() + CHECK_SECONDS):
            for key in _PDF_WORDS:
                value = item[key] if key in item else None
                if isinstance(value, (str, bytes)):
                    found.append(unquote(_as_words(value)))
    elif ext == ".docx":
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(".rels"):  # where its links lead
                    links = ElementTree.fromstring(archive.read(name))
                    found += [
                        unquote(link.get("Target", ""))
                        for link in links
                        if link.get("TargetMode") == "External"
                    ]
                elif name.startswith("docProps/") and name.endswith(".xml"):
                    for node in ElementTree.fromstring(archive.read(name)).iter():
                        found += [node.text or "", *node.attrib.values()]
                elif name.endswith(".xml") and name.startswith(("word/", "customXml/")):
                    if not name.startswith(_DOCX_LOOKS):
                        found += _hidden_words(ElementTree.fromstring(archive.read(name)))
    elif ext in IMAGE_EXTENSIONS:
        with Image.open(path) as img:
            img.load()  # text kept after the picture is only read then
            exif = img.getexif()
            notes = {
                **img.info,
                **getattr(img, "text", {}),
                **dict(exif),
                **dict(exif.get_ifd(0x8769)),
            }
            for key, value in notes.items():
                if key not in ("icc_profile", "exif"):
                    found += [str(key), _as_words(value)]
    return "\n".join(found)


# The parts of a Word file that only say how it looks.
_DOCX_LOOKS = (
    "word/styles",
    "word/theme/",
    "word/fontTable",
    "word/numbering",
    "word/webSettings",
)


def _hidden_words(root: ElementTree.Element) -> list[str]:
    """Field codes, bookmark and content control names, variables and the like."""
    words = [value for node in root.iter() for value in node.attrib.values()]
    codes = {f"{_WORD}instrText", f"{_WORD}delInstrText"}
    for paragraph in root.iter(f"{_WORD}p"):  # Word may split one code over several runs
        words.append("".join(n.text or "" for n in paragraph.iter() if n.tag in codes))
    return words


def _as_words(value: object) -> str:
    """A note as text, whichever way it was written."""
    if not isinstance(value, bytes):
        return str(value)
    plain = value.replace(b"\x00", b"").decode("utf-8", "ignore")
    wide = (value.decode(order, "ignore") for order in ("utf-16-le", "utf-16-be"))
    return "\n".join([plain, *wide])


def _holds_something(root: ElementTree.Element) -> bool:
    drawn = {f"{_WORD}{name}" for name in ("drawing", "pict", "object")}
    written = {f"{_WORD}t", f"{_WORD}delText"}
    return any(
        node.tag in drawn or (node.tag in written and (node.text or "").strip())
        for node in root.iter()
    )


def _unread_in_docx(path: Path) -> str | None:
    """Only a file that is body text and tables alone has been read in full."""
    with zipfile.ZipFile(path) as archive:
        if sum(info.file_size for info in archive.infolist()) > MAX_CHECK_BYTES:
            return "it is too large to check"
        for name in archive.namelist():
            if (
                name in _DOCX_READ
                or name.endswith(("/", ".rels"))
                or name.startswith("word/theme/")
            ):
                continue
            skipped = next((why for part, why in _DOCX_SKIPPED if part.fullmatch(name)), None)
            if skipped:
                if _holds_something(ElementTree.fromstring(archive.read(name))):
                    return skipped
            elif name == "word/people.xml":  # who wrote comments
                if len(ElementTree.fromstring(archive.read(name))):
                    return "the comments were not read"
            elif name.startswith("customXml/") and name.endswith(".xml"):
                root = ElementTree.fromstring(archive.read(name))
                if any((node.text or "").strip() for node in root.iter()):
                    return "data stored beside its text was not read"
            elif name.startswith(("word/media/", "docProps/thumbnail")):
                return "a picture or drawing in it was not read"
            else:
                return "it holds parts that were not read"
        body = ElementTree.fromstring(archive.read("word/document.xml"))
    tags = {node.tag for node in body.iter()}
    for names, why in _DOCX_BODY_SKIPPED:
        if tags & {f"{_WORD}{name}" for name in names}:
            return why
    read = "".join(_extract_docx(path).split())
    for paragraph in body.iter(f"{_WORD}p"):
        text = "".join(n.text or "" for n in paragraph.iter() if n.tag == f"{_WORD}t")
        if "".join(text.split()) not in read:
            return "part of its text was not read"
    return None
