"""Check that the app runs on the installer's libraries alone. CI runs it in an environment
that holds only ``requirements-bundle.txt``.

    python scripts/check_bundle.py         no add-on is there, the app imports and reads text
    python scripts/check_bundle.py --api   also start the API (needs the database in DATABASE_URL)
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Never in the installer (``av`` carries GPL libraries) or only ever added by an Install button.
ADDONS = ("av", "faster_whisper", "ctranslate2", "torch", "docling", "onnxruntime")
PARTS = ("app.main", "app.workers.arq_worker", "app.watcher.daemon")
WORDS = "the invoice for the harbour works"


def _pdf(path: Path) -> None:
    """A one-page PDF with WORDS on it, written by hand: no library here writes one."""
    stream = f"BT /F1 12 Tf 72 720 Td ({WORDS}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    out += b"startxref\n%d\n%%%%EOF\n" % table
    path.write_bytes(bytes(out))


def _docx(path: Path) -> None:
    """The smallest Word file: what it is, where its text is, and the text."""
    types = "http://schemas.openxmlformats.org/package/2006"
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{types}/content-types"><Default Extension="rels" ContentType='
            '"application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{word}"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{types}/relationships"><Relationship Id="rId1" Type='
            '"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
            ' Target="word/document.xml"/></Relationships>',
        )
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{WORDS}</w:t></w:r></w:p></w:body></w:document>",
        )


def _check_reading(folder: Path) -> None:
    from app.services.extractors import extract_content_cpu
    from app.services.readers.items import Limits
    from app.services.readers.process import read_whole

    (folder / "note.txt").write_text(WORDS, encoding="utf-8")
    _docx(folder / "note.docx")
    _pdf(folder / "note.pdf")
    for name in ("note.txt", "note.docx", "note.pdf"):
        found = extract_content_cpu(
            folder / name, asset_id="bundle-check", thumbnail_cache_dir=folder / "thumbnails"
        )
        text = found.text
        if name.endswith(".docx"):
            whole = read_whole(folder / name, Limits())
            text = whole.text if whole else ""
        assert WORDS in text, f"{name} was not read"


def _check_speech(folder: Path) -> None:
    """Without the add-on a recording waits, and the System Check page says so."""
    from app.modules.system_check import check
    from app.services import transcription

    outcome = asyncio.run(transcription.transcribe(folder / "call.mp3"))
    assert outcome.source == transcription.SOURCE_WAITING
    media = check._media(check._detect_local())
    assert "wait to be transcribed" in media.now, media.now


def _check_api() -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="http://localhost") as client:
        answer = client.get("/api/health")
        assert answer.status_code == 200, answer.text


def main(argv: list[str]) -> int:
    there = [name for name in ADDONS if importlib.util.find_spec(name)]
    if there:
        print(f"These must not be among the installer's libraries: {', '.join(there)}")
        return 1
    for part in PARTS:
        importlib.import_module(part)
    with tempfile.TemporaryDirectory() as folder:
        _check_reading(Path(folder))
        _check_speech(Path(folder))
    if "--api" in argv:
        _check_api()
    print("The app runs on the installer's libraries alone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
