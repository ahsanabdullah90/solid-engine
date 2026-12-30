"""The web page reader: what a page shows, what it hides, and how its bytes become text."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.readers import web
from app.services.readers.items import Limits, Part, Reason, Segment, Skipped, TooLarge

URDU = "یہ ایک صفحہ ہے"


def _shown(markup: str) -> str:
    """The words a page shows, with the hidden parts left out."""
    return "".join(
        item.text
        for item in web.read_html(markup)
        if isinstance(item, Segment) and item.part is Part.BODY
    )


# ----------------------------------------------------------------- what a page shows
def test_paragraphs_headings_and_cells_stay_on_their_own_lines() -> None:
    markup = (
        "<h1>Title</h1><p>first</p><p>second</p>"
        "<table><tr><td>a1</td><td>a2</td></tr><tr><td>b1</td><td>b2</td></tr></table>"
    )
    lines = [line.strip() for line in _shown(markup).split("\n")]
    assert lines == ["Title", "first", "second", "a1 a2", "b1 b2"]


def test_alt_and_title_text_is_shown() -> None:
    markup = '<img alt="red box"><p title="page note">words</p>'
    assert list(web.read_html(markup)) == [Segment(Part.BODY, "red box\npage note\nwords")]


def test_text_in_scripts_styles_templates_comments_and_attributes_is_kept_hidden() -> None:
    markup = (
        "<p>shown</p>"
        '<script>var s = "script-words";</script>'
        "<style>p { color: red }</style>"
        "<template><b>template-words</b></template>"
        "<!--comment-words-->"
        '<input value="box-words">'
        "<p>after</p>"
    )
    assert list(web.read_html(markup)) == [
        Segment(Part.BODY, "shown\nafter"),
        Segment(
            Part.METADATA,
            'var s = "script-words";\np { color: red }\ntemplate-words\ncomment-words\nbox-words',
            keep=False,
        ),
    ]


def test_text_after_a_closed_script_is_shown_again() -> None:
    assert _shown("<p>before</p><script>hidden-words</script><p>after</p>") == "before\nafter"


def test_a_picture_written_into_the_page_is_skipped_and_its_data_kept_nowhere() -> None:
    markup = '<img alt="a logo" src="data:image/png;base64,AAAA"><p>words</p>'
    assert list(web.read_html(markup)) == [
        Segment(Part.BODY, "a logo\nwords"),
        Skipped(Part.PICTURE, Reason.PICTURE),
    ]


def test_another_file_written_into_the_page_is_an_attachment() -> None:
    markup = '<p>see the file</p><a href="data:application/pdf;base64,AAAA">open</a>'
    assert list(web.read_html(markup)) == [
        Segment(Part.BODY, "see the file\nopen"),
        Skipped(Part.ATTACHMENT, Reason.ATTACHMENT),
    ]


@pytest.mark.parametrize("markup", ["", "\n  \n"], ids=["empty", "blank-lines"])
def test_an_empty_page_gives_nothing(markup: str) -> None:
    assert list(web.read_html(markup)) == []


def test_keep_is_passed_on_to_the_shown_text() -> None:
    assert list(web.read_html("<p>words</p>")) == [Segment(Part.BODY, "words")]
    assert list(web.read_html("<p>words</p>", keep=False)) == [
        Segment(Part.BODY, "words", keep=False)
    ]


# ----------------------------------------------------------------- bytes to text
@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"words", "words"),
        (b"\xef\xbb\xbfwords", "words"),
        (URDU.encode(), URDU),
    ],
    ids=["utf-8", "utf-8-with-mark", "urdu"],
)
def test_utf8_text_is_read_with_or_without_its_mark(data: bytes, text: str) -> None:
    assert web.decode(data) == (text, True)


@pytest.mark.parametrize(
    "data",
    [b"\xff\xfe" + "words".encode("utf-16-le"), b"\xfe\xff" + "words".encode("utf-16-be")],
    ids=["little-endian", "big-endian"],
)
def test_utf16_text_is_read_from_its_mark(data: bytes) -> None:
    assert web.decode(data) == ("words", True)


def test_a_declared_cp1252_page_is_read_as_cp1252() -> None:
    assert web.decode("café €".encode("cp1252"), "windows-1252") == ("café €", True)


def test_an_unknown_declared_name_gives_a_guess_that_does_not_count() -> None:
    assert web.decode(b"words", "no-such-charset") == ("words", False)


@pytest.mark.parametrize(
    ("declared", "text"),
    [(None, "ab\u00ffcd"), ("utf-8", "ab\ufffdcd")],
    ids=["guessed-cp1252", "declared-utf-8"],
)
def test_bytes_that_are_not_utf8_do_not_count_as_read(declared: str | None, text: str) -> None:
    assert web.decode(b"ab\xffcd", declared) == (text, False)


@pytest.mark.parametrize(
    ("data", "whole", "result"),
    [
        (b"ab\xc3", False, ("ab", True)),
        (b"ab\xc3", True, ("ab\u00c3", False)),
        (b"ab\xc3\xa9", True, ("ab\u00e9", True)),
    ],
    ids=["cut-at-the-end-of-a-part", "cut-at-the-end-of-the-file", "whole-character"],
)
def test_a_character_cut_in_two_at_the_end(
    data: bytes, whole: bool, result: tuple[str, bool]
) -> None:
    assert web.decode(data, whole=whole) == result


def test_text_with_a_nul_character_does_not_count_as_read() -> None:
    assert web.decode(b"ab\x00cd") == ("ab\x00cd", False)


# ----------------------------------------------------------------- reading a file
def test_a_page_that_declares_its_charset_is_read_with_it(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_bytes('<meta charset="windows-1252"><p>café €</p>'.encode("cp1252"))
    assert list(web.read(path, Limits())) == [
        Segment(Part.BODY, "café €"),
        Segment(Part.METADATA, "windows-1252", keep=False),
    ]


def test_an_undecodable_page_is_reported_damaged_and_its_text_still_read(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_bytes(b"<p>words</p><!--\xff-->")
    items = list(web.read(path, Limits()))
    assert items[0] == Skipped(Part.BODY, Reason.DAMAGED)
    assert Segment(Part.BODY, "words") in items


def test_a_page_in_urdu_is_read(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    path.write_bytes(f"<p>{URDU}</p>".encode())
    assert list(web.read(path, Limits())) == [Segment(Part.BODY, URDU)]


def test_a_page_over_the_file_limit_is_not_read(tmp_path: Path) -> None:
    path = tmp_path / "p.html"
    data = b"<p>words</p>"
    path.write_bytes(data)
    with pytest.raises(TooLarge):
        list(web.read(path, Limits(file_bytes=len(data) - 1)))
    assert list(web.read(path, Limits(file_bytes=len(data)))) == [Segment(Part.BODY, "words")]
