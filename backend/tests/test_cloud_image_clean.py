"""A consented picture goes to the cloud as pixels only: none of the text stored inside it."""

from __future__ import annotations

import base64
import io

import pytest
from PIL import Image, PngImagePlugin

from app.services.llm_clients import prepare_image_for_claude

SECRET = "SECRET-TEXT"
XMP = f"<x:xmpmeta xmlns:x='adobe:ns:meta/'>{SECRET}-xmp</x:xmpmeta>".encode()
# A JPEG APP13 block as Photoshop writes it, holding an IPTC caption.
CAPTION = f"{SECRET}-iptc".encode()
IPTC = b"\x1c\x02\x78" + len(CAPTION).to_bytes(2, "big") + CAPTION
APP13 = (
    b"Photoshop 3.0\x008BIM\x04\x04\x00\x00"
    + len(IPTC).to_bytes(4, "big")
    + IPTC
    + (b"\x00" if len(IPTC) % 2 else b"")
)


def _exif() -> Image.Exif:
    exif = Image.Exif()
    exif[0x010E] = f"{SECRET}-description"  # ImageDescription
    exif[0x013B] = f"{SECRET}-artist"  # Artist
    return exif


def _jpeg(path) -> None:
    Image.new("RGB", (40, 30), "red").save(
        path,
        format="JPEG",
        comment=f"{SECRET}-comment".encode(),
        exif=_exif(),
        xmp=XMP,
        extra=b"\xff\xed" + (len(APP13) + 2).to_bytes(2, "big") + APP13,
        icc_profile=f"{SECRET}-icc".encode(),
    )


def _png(path, mode: str) -> None:
    text = PngImagePlugin.PngInfo()
    text.add_text("Comment", f"{SECRET}-text")
    text.add_text("Caption", f"{SECRET}-ztxt", zip=True)
    text.add_itxt("XML:com.adobe.xmp", XMP.decode())
    Image.new(mode, (40, 30)).save(
        path, format="PNG", pnginfo=text, exif=_exif(), icc_profile=f"{SECRET}-icc".encode()
    )


def _webp(path) -> None:
    Image.new("RGB", (40, 30), "blue").save(path, format="WEBP", exif=_exif(), xmp=XMP)


def _tiff(path) -> None:
    Image.new("RGB", (40, 30), "green").save(
        path, format="TIFF", description=f"{SECRET}-description", artist=f"{SECRET}-artist"
    )


def _gif(path) -> None:
    Image.new("P", (40, 30)).save(path, format="GIF", comment=f"{SECRET}-comment".encode())


def _jpeg_segments(data: bytes) -> set[int]:
    found, at = set(), 2
    while at + 4 <= len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        found.add(marker)
        if marker == 0xDA:  # the picture itself starts
            break
        at += 2 + int.from_bytes(data[at + 2 : at + 4], "big")
    return found


def _png_chunks(data: bytes) -> set[str]:
    found, at = set(), 8
    while at + 8 <= len(data):
        found.add(data[at + 4 : at + 8].decode("ascii"))
        at += 12 + int.from_bytes(data[at : at + 4], "big")
    return found


@pytest.mark.parametrize(
    ("name", "make"),
    [
        ("photo.jpg", _jpeg),
        ("scan.png", lambda p: _png(p, "RGB")),
        ("cutout.png", lambda p: _png(p, "RGBA")),
        ("photo.webp", _webp),
        ("scan.tiff", _tiff),
        ("moving.gif", _gif),
    ],
)
def test_no_text_from_the_file_is_in_what_is_sent(tmp_path, name, make) -> None:
    path = tmp_path / name
    make(path)
    prepared = prepare_image_for_claude(path.read_bytes())
    assert prepared is not None
    media_type, encoded = prepared
    data = base64.b64decode(encoded)

    assert SECRET.encode() not in data
    if media_type == "image/jpeg":
        # JFIF header, tables, frame and scan: no comment, EXIF/XMP, ICC or IPTC block.
        assert _jpeg_segments(data) <= {0xE0, 0xDB, 0xC0, 0xC4, 0xDA}
    else:
        assert _png_chunks(data) <= {"IHDR", "PLTE", "tRNS", "IDAT", "IEND"}
    with Image.open(io.BytesIO(data)) as sent:
        assert sent.size == (40, 30)
