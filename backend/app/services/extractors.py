from __future__ import annotations

import logging
import re
import time
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree

from PIL import Image

from app.config import settings
from app.services.hashing import openable_path
from app.services.readers import web
from app.services.readers.items import Limits, Part, Reason
from app.services.readers.kinds import other_than_named
from app.services.readers.process import ReaderProcess
from app.services.readers.result import ReadResult

try:
    from pypdf import PdfReader
    from pypdf.generic import IndirectObject
except ImportError:  # pragma: no cover
    PdfReader = None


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

# How much of a file's text is read and searched: what STORED_CHUNKS passages hold.
READ_TEXT_CHARS = 420_000
# What may leave this computer is judged as it was when a file had at most these:
# an upload's text, and a passage sent to a cloud AI, come from the first CHECKED_CHUNKS.
UPLOAD_TEXT_CHARS = 32_000
CHECKED_CHUNKS = 24
# Office files, email and web pages: what is searched is what the whole-file reader got.
READER_TEXT_EXTENSIONS = frozenset(
    {".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm", ".eml", ".html", ".htm", ".zip"}
)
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
    # A photo's date, camera and place. Kept on this computer: never part of the text.
    photo: dict | None = None


def _heading(line: str) -> str | None:
    """The words of a Markdown "# heading" line, or None.

    Counted by hand: a pattern for this took 41 seconds on a line with 3,000 spaces.
    """
    rest = line.lstrip()
    if len(line) - len(rest) > 3:
        return None
    marks = len(rest) - len(rest.lstrip("#"))
    after = rest[marks:]
    if not 1 <= marks <= 6 or not after[:1].isspace():
        return None
    return after.strip().rstrip("#").rstrip() or None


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


# The most pieces of one file's text that are stored: about 140 pages. Measured with a made-up
# file of 400 pieces: 2 MB of database, 8 MB with search vectors.
STORED_CHUNKS = 400
# A text longer than this had more than an earlier version of the app kept passages of.
EARLIER_TEXT_CHARS = 20_000
# How many passages of a file an earlier version kept at most. A file that has this many may go
# on past them, however short its text: 30 pages of one line each are 30 passages.
EARLIER_STORED_CHUNKS = 24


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
        title = _heading(line)
        if title:
            body = "\n".join(buf).strip()
            if body:
                sections.append((current_heading, body))
            current_heading = title[:256]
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
    page_texts: Sequence[tuple[int | None, str]], *, max_chars: int = 1200, overlap: int = 150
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


def _degrees(value: Any, side: Any) -> float:
    degrees, minutes, seconds = (float(part) for part in value)
    number = degrees + minutes / 60 + seconds / 3600
    return round(-number if str(side).upper() in ("S", "W") else number, 6)


def _photo_facts(img: Image.Image) -> dict | None:
    """When, with what and where a picture was taken, as far as it says.

    {} means it says none of these; None that its notes could not be looked at.
    """
    facts: dict[str, Any] = {}
    try:
        exif = img.getexif()
        taken = exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132)
        if taken:
            facts["taken"] = str(taken).strip("\x00 ")[:32]
        maker, model = (str(exif.get(tag) or "").strip("\x00 ") for tag in (0x010F, 0x0110))
        if maker or model:
            facts["camera"] = model if model.startswith(maker) else f"{maker} {model}".strip()
            facts["camera"] = facts["camera"][:120]
        gps = exif.get_ifd(0x8825)
        if gps.get(2) and gps.get(4):
            latitude = _degrees(gps[2], gps.get(1))
            longitude = _degrees(gps[4], gps.get(3))
            if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                facts["place"] = [latitude, longitude]
    except Exception as exc:  # odd or broken notes never stop the file being read
        logger.debug("Photo notes skipped: %s", type(exc).__name__)
        return None
    return facts


def photo_facts_of(path: str | Path) -> dict | None:
    """A picture's date, camera and place. None when it could not be opened."""
    if other_than_named(Path(path)):
        return {}  # not a picture at all, and never opened as one
    try:
        with Image.open(openable_path(path)) as img:
            return _photo_facts(img)
    except Exception as exc:
        logger.debug("Photo notes skipped: %s", type(exc).__name__)
        return None


def _extract_plain_text(file_path: Path) -> str:
    most = READ_TEXT_CHARS * 4  # no character is longer than four bytes
    try:
        with file_path.open("rb") as f:
            data = f.read(most + 1)
    except OSError:
        return ""
    text, _sound = web.decode(data[:most], whole=len(data) <= most)
    return text[:READ_TEXT_CHARS].strip()


def _extract_pdf_pages(file_path: Path) -> tuple[str, int, list[tuple[int, str]]]:
    if PdfReader is None:
        return "", 0, []
    try:
        reader = PdfReader(str(file_path))
        chunks: list[str] = []
        page_texts: list[tuple[int, str]] = []
        total_len = 0
        for idx, page in enumerate(reader.pages, start=1):
            try:  # one broken page does not take the text of the others with it
                page_text = (page.extract_text() or "").replace("\x00", "").strip()
            except MemoryError:
                raise
            except Exception as exc:
                logger.warning("Page %d could not be read: %s", idx, type(exc).__name__)
                continue
            if page_text:
                chunks.append(page_text)
                page_texts.append((idx, page_text))
                total_len += len(page_text)
                if total_len >= READ_TEXT_CHARS:
                    break
        return "\n\n".join(chunks)[:READ_TEXT_CHARS], len(reader.pages), page_texts
    except MemoryError:
        raise  # the reader process says so: it is not the same as a file with no text
    except Exception as exc:
        logger.warning("Fast PDF extraction failed for %s: %s", file_path, exc)
        return "", 0, []


class TooSlow(Exception):
    """The fast PDF reading ran past its time, or the file ended the process reading it."""


class Stopped(Exception):
    """The app is closing: the file is read another time, and no try is counted."""


# A long, healthy PDF on a slow laptop must not count as one that takes too long.
FAST_PDF_SECONDS = 180.0


def _fast_pdf_job(path: Path, limits: Limits) -> Any:
    return _extract_pdf_pages(path)


# A PDF can keep its reader busy for ever, so it is read in a process that can be ended.
pdf_process = ReaderProcess(_fast_pdf_job, seconds=FAST_PDF_SECONDS)


def _pdf_in_child(path: Path) -> tuple[str, int, list[tuple[int, str]]]:
    found: Any = pdf_process.read(path, limits=Limits(ocr_pages=0))
    if isinstance(found, tuple):
        return found
    if found is None and pdf_process.closed:
        raise Stopped
    if found is None or any(s.reason == Reason.TIMEOUT for s in found.skipped):
        raise TooSlow
    return "", 0, []  # it ended its reader three times: the whole-file reading says why


_PART_NAMES = {
    Part.HEADER: "Header",
    Part.FOOTER: "Footer",
    Part.COMMENT: "Comment",
    Part.NOTE: "Note",
    Part.SHEET: "Sheet",
    Part.SLIDE: "Slide",
    Part.ATTACHMENT: "Attachment",
}


def chunks_from_reading(reading: ReadResult) -> list[ExtractedChunk]:
    """Search passages from a whole-file reading, each naming the part it came from."""
    chunks: list[ExtractedChunk] = []
    for section in reading.sections:
        heading = _PART_NAMES.get(section.part)
        if heading and section.number is not None:
            heading = f"{heading} {section.number}"
        for piece in _split_text_segments(section.text):
            chunks.append(ExtractedChunk(chunk_index=len(chunks), content=piece, heading=heading))
    return chunks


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

    if claimed := other_than_named(path):
        # Never opened as what it claims to be: only its name is searched.
        logger.info("A %s file is %s by its content", ext, claimed)
        return ExtractionResult()

    if ext in READER_TEXT_EXTENSIONS:
        # Only the reader in its own process opens these: its text is what gets searched.
        return ExtractionResult()

    if ext in TEXT_EXTENSIONS:
        text = _extract_plain_text(path)
        chunks = (
            chunk_markdown_text(text) if ext in {".md", ".markdown"} else chunk_plain_text(text)
        )
        return ExtractionResult(text=text, preview=text[:PREVIEW_CHARS], chunks=chunks)

    if ext == ".pdf":
        text, pages, page_texts = _pdf_in_child(path)
        needs_ocr = len(text.strip()) < SPARSE_PDF_THRESHOLD
        return ExtractionResult(
            text=text,
            preview=text[:PREVIEW_CHARS],
            needs_ocr=needs_ocr,
            metadata={"pages": pages},
            chunks=chunk_pdf_pages(page_texts),
        )

    if ext in IMAGE_EXTENSIONS:
        thumb = _generate_thumbnail(path, asset_id, cache_dir)
        meta: dict = {}
        facts: dict | None = None
        try:
            with Image.open(path) as img:
                meta["width"], meta["height"] = img.size
                meta["format"] = img.format
                facts = _photo_facts(img)
        except Exception as exc:
            logger.debug("Image metadata read skipped for %s: %s", path, exc)
        return ExtractionResult(
            text="",
            preview="",
            needs_ocr=True,  # Scanned receipts/screenshots benefit from local OCR
            thumbnail_path=thumb,
            metadata=meta,
            photo=facts,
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


def unread_parts(file_path: str | Path) -> str | None:
    """What of a PDF or picture the readers skip, in plain words; None if nothing.

    For a check that must know the whole file was read, such as before an upload: a file goes
    only when all of it was read. One that is damaged, locked, too large or cannot be looked
    into counts as not read. The words never carry anything from inside the file.
    """
    path = openable_path(file_path)
    ext = path.suffix.lower()
    if ext != ".pdf" and ext not in IMAGE_EXTENSIONS:
        return None  # nothing to look into: the stored facts decide
    try:
        if path.stat().st_size > MAX_CHECK_BYTES:
            return "it is too large to check"
        if ext == ".pdf":
            return _unread_in_pdf(path, time.monotonic() + CHECK_SECONDS)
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


def _refuse_too_large(path: Path) -> None:
    """Sizes as the ZIP list states them, checked before any part is unpacked into memory."""
    limits = Limits()
    with zipfile.ZipFile(path) as archive:
        sizes = [i.file_size for i in archive.infolist() if i.filename.endswith((".xml", ".rels"))]
    if sum(sizes) > limits.unpacked_bytes or max(sizes, default=0) > limits.part_bytes:
        raise ValueError("too large to look into")


def words_outside_text(file_path: str | Path) -> str:
    """The words a file carries beside its text, which go wherever the file goes.

    PDF properties, bookmarks and link addresses; a Word file's properties, link addresses,
    field codes, names and variables; a picture's own notes. Raises when the file cannot be
    looked into.
    """
    path = openable_path(file_path)
    ext = path.suffix.lower()
    found: list[str] = []
    if ext == ".docx":
        _refuse_too_large(path)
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
