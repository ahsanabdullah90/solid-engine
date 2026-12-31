"""A page read too badly is not kept as words; a scanned PDF's passages keep their page."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from PIL import Image
from test_api_routes import client  # noqa: F401
from test_api_routes import pytestmark as needs_database
from test_page_ocr import _pdf, _read, _Reader, _scanned, _use

from app.db.models import ActionProposal, Asset, ProposalActionType, ProposalStatus
from app.db.session import AsyncSessionLocal
from app.modules.chat import rag
from app.modules.cloud_storage import routes_cloud
from app.modules.sorting import nodes
from app.services import cloud_check, ocr, read_result
from app.services.extractors import chunk_pdf_pages
from app.services.read_result import why_file_stays, why_text_stays
from app.services.readers import scan
from app.services.readers.items import Reason
from app.workers import arq_worker

WORDS = "the quick report about the garden wall"


@pytest.mark.parametrize(("sure", "kept"), [(49.0, False), (50.0, True), (96.0, True)])
def test_a_page_read_too_badly_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sure: float, kept: bool
) -> None:
    _use(monkeypatch, _Reader(WORDS, sure=sure))

    result = _read(_pdf(tmp_path, _scanned("x")))

    assert (WORDS in result.text) is kept
    assert (result.read_by is not None) is kept
    if not kept:
        assert [s.reason for s in result.skipped][-1] == Reason.NEEDS_OCR
        assert not result.text_complete


def test_a_private_number_on_a_badly_read_page_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _Reader("account IBAN GB82 WEST 1234 5698 7654 32", sure=20.0))

    result = _read(_pdf(tmp_path, _scanned("x")))

    assert result.private_found and "IBAN" not in result.text


def test_a_reader_that_does_not_say_how_sure_it_is_keeps_its_words() -> None:
    assert not scan.too_unclear(None) and not scan.too_unclear([])


class _Sure:
    """Like Tesseract: the text of each page and how sure it is, page by page."""

    name = "tesseract"
    label = "Tesseract"
    gives_certainty = True

    def __init__(self, *pages: tuple[str, float]) -> None:
        self.pages = list(pages)

    def read_page(self, image: Path, timeout: float) -> tuple[str, list[float]]:
        text, sure = self.pages.pop(0)
        self.pages.append((text, sure))  # the next reading of the file says the same
        return text, [sure] * len(text.split())


def _two_pages(folder: Path) -> Path:
    return _pdf(folder, _scanned("a"), _scanned("b"))


async def test_a_scanned_pdf_keeps_the_page_of_each_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: _Sure(("first page", 95), ("second", 95)))

    outcome = await ocr.read_scanned(_two_pages(tmp_path))

    assert outcome.pages == ((1, "first page"), (2, "second"))
    assert [c.page_number for c in chunk_pdf_pages(list(outcome.pages))] == [1, 2]


@pytest.mark.parametrize(
    ("second", "source", "pages"),
    [(95, "tesseract", ((2, "good words"),)), (30, "ocr_unclear", ())],
)
async def test_pages_read_too_badly_are_left_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second: float,
    source: str,
    pages: tuple[tuple[int, str], ...],
) -> None:
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: _Sure(("rubbish", 30), ("good words", second)))

    outcome = await ocr.read_scanned(_two_pages(tmp_path))

    assert (outcome.source, outcome.pages) == (source, pages)


async def test_a_photo_read_too_badly_stores_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Image.new("RGB", (1200, 400), "white").save(tmp_path / "photo.png")
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    monkeypatch.setattr(ocr, "light_engine", lambda: _Sure(("oro 7a", 30)))

    outcome = await ocr.read_scanned(tmp_path / "photo.png")

    assert (outcome.text, outcome.source) == ("", ocr.SOURCE_UNCLEAR)


def test_upload_says_the_text_could_not_be_read() -> None:
    asset = Asset(ext=".png", text_source=ocr.SOURCE_UNCLEAR, size_bytes=10)

    reason = cloud_check._not_read_in_full(asset, "", 0)

    assert reason == "the text in it could not be read well enough"


@needs_database
@pytest.mark.parametrize("job", ["new", "waiting"])
@pytest.mark.parametrize(
    ("name", "pages"),
    [
        ("photo.png", (("passport", 30),)),
        ("scan.pdf", (("account IBAN GB82 WEST 1234 5698 7654 32", 30), ("good words", 95))),
    ],
)
async def test_a_private_word_on_a_page_not_kept_holds_the_file_here(
    client: httpx.AsyncClient,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    pages: tuple[tuple[str, float], ...],
    job: str,
) -> None:
    folder = tmp_path / "Scans"
    folder.mkdir()
    if name.endswith(".png"):
        Image.new("RGB", (1200, 400), "white").save(folder / name)
    else:
        (folder / name).write_bytes(_two_pages(tmp_path).read_bytes())
    created = await client.post(
        "/api/roots", json={"name": "Scans", "root_path": str(folder), "local_only": False}
    )
    assert (await client.post(f"/api/roots/{created.json()['id']}/reconcile")).status_code == 200
    asset_id = (await client.get("/api/assets")).json()[0]["id"]
    monkeypatch.setattr(ocr, "docling_usable", lambda: False)
    reader = _Sure(*pages)
    monkeypatch.setattr(arq_worker, "can_read_scans", lambda: True)
    if job == "waiting":  # it arrived before there was a reader
        monkeypatch.setattr(ocr, "light_engine", lambda: None)
        monkeypatch.setattr(scan, "engine", lambda: None)
        await arq_worker.extract_and_embed_job({}, asset_id)
        monkeypatch.setattr(ocr, "light_engine", lambda: reader)
        monkeypatch.setattr(scan, "engine", lambda: reader)
        await arq_worker.read_waiting_files_job({})
    else:
        monkeypatch.setattr(ocr, "light_engine", lambda: reader)
        monkeypatch.setattr(scan, "engine", lambda: reader)
        await arq_worker.extract_and_embed_job({}, asset_id)

    async with AsyncSessionLocal() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        kept = asset.extracted_text_preview or ""
        assert "passport" not in kept and "IBAN" not in kept
        assert asset.private_found
        # A later background reading of the same file does not lower it.
        await read_result.read_again(db, asset, download=False)
        await db.commit()
        await db.refresh(asset)
        # Sorting, chat and upload, whatever was approved before.
        db.add(
            ActionProposal(
                langgraph_thread_id=f"ok-{asset.id}",
                asset_id=asset.id,
                action_type=ProposalActionType.CLOUD_SEND,
                payload={"file_sha256": asset.sha256},
                status=ProposalStatus.APPROVED,
            )
        )
        await db.commit()
        assert why_text_stays(asset) == "file looks private"
        assert rag.context_is_private(
            [("", asset)],
            scope_sensitive=False,
            local_only_roots=set(),
            sensitive_asset_ids=set(),
        )
        assert why_file_stays(asset, asset.sha256) == "file looks private"
        assert await routes_cloud._upload_block_reason(db, asset) == "file looks private"
        state = await nodes.privacy_gate_node(
            {"asset_id": asset_id, "full_path": asset.full_path, "filename": asset.filename}
        )
        assert state["is_sensitive"]
