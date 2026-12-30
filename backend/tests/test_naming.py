"""What a file would be called from a project's templates."""

from datetime import UTC, date, datetime

import pytest

from app.services.naming import document_date, template_error, type_word, wanted_name

CHANGED = datetime(2025, 7, 14, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 30)
NAME = "{date} {type} {name}"


def wanted(filename="scan.pdf", text="", **kwargs):
    kwargs.setdefault("name_template", NAME)
    kwargs.setdefault("today", TODAY)
    return wanted_name(filename, text, CHANGED, **kwargs)


def test_date_and_kind_come_from_the_document() -> None:
    result = wanted(
        text="INVOICE\nInvoice date: 5 March 2026\nTotal 100",
        folder_template="{year}/{type}",
    )

    assert result.filename == "2026-03-05 Invoice scan.pdf"
    assert result.folder_parts == ("2026", "Invoice")
    assert result.date_source == "document"
    assert result.notes == ("The date is from the document.",)


def test_without_a_sure_date_the_files_own_is_used_and_said() -> None:
    result = wanted(text="Date: 03/04/2026")

    assert result.filename == "2025-07-14 Document scan.pdf"
    assert result.date_source == "file"
    assert "last changed" in result.notes[0]


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("Date: 2026-03-05", date(2026, 3, 5)),
        ("Dated 25/03/2026", date(2026, 3, 25)),
        ("Name: A    Issue date - March 5, 2026", date(2026, 3, 5)),
        ("تاریخ: ۵ مارچ ۲۰۲۶", date(2026, 3, 5)),  # noqa: RUF001
        ("Date: ٠٥/٠٥/٢٠٢٦", date(2026, 5, 5)),  # noqa: RUF001
        ("Date: 05/03/2026", None),
        ("Date of birth: 5 March 1990", None),
        ("Expiry date: 5 March 2026", None),
        ("Due date: 5 March 2026", None),
        ("Date: 5 March 2026\nDate: 6 March 2026", None),
        ("Date: 5 March 2026\nDate: 5 March 2026", date(2026, 3, 5)),
        ("Date: 5 March 1900", None),
        ("Date: 5 March 2090", None),
        ("Date: 31 December 2026", date(2026, 12, 31)),
        ("We met on 5 March 2026.", None),
    ],
)
def test_which_dates_are_sure(text: str, day: date | None) -> None:
    assert document_date(text, TODAY) == day


@pytest.mark.parametrize(
    ("filename", "text", "word"),
    [
        ("a.pdf", "Invoice for the rental agreement", "Invoice"),
        ("a.pdf", "This lease is made", "Lease"),
        ("a.pdf", "That is advisable, a letter", "Letter"),
        ("a.pdf", "Passport of the holder", "Document"),
        ("my_cnic.pdf", "", "Document"),
        ("a.pdf", "Medical report", "Document"),
        ("a.pdf", "", "Document"),
    ],
)
def test_the_kind_of_document(filename: str, text: str, word: str) -> None:
    assert type_word(filename, text) == word


@pytest.mark.parametrize(
    "name_template",
    [NAME, "{name} {date}", "{type} - {name} ({year})", "{date}_{name}", "{date} {type}", "{name}"],
)
@pytest.mark.parametrize("filename", ["scan.pdf", "2025-07-14 scan.pdf", "Document scan.pdf"])
def test_naming_a_named_file_again_changes_nothing(name_template: str, filename: str) -> None:
    first = wanted(filename, name_template=name_template)

    assert wanted(first.filename, name_template=name_template).filename == first.filename


@pytest.mark.parametrize("numbered", ["_1", " (2)"])
def test_a_number_added_for_a_taken_name_is_left_alone(numbered: str) -> None:
    name = f"scan 2025-07-14{numbered}.pdf"

    assert wanted(name, name_template="{name} {date}").filename == name


def test_a_date_or_kind_already_there_is_not_added_twice() -> None:
    assert wanted("2025-07-14 scan.pdf").filename == "2025-07-14 Document scan.pdf"


@pytest.mark.parametrize("filename", ["passport AB1234567.pdf", "medical notes.pdf"])
def test_a_private_name_stays_and_only_the_folder_is_suggested(filename: str) -> None:
    result = wanted(filename, "Passport", folder_template="{year}/{type}")

    assert result.filename == filename
    assert result.folder_parts == ("2025", "Document")
    assert "stays as it is" in " ".join(result.notes)


def test_private_words_are_left_out_of_what_is_built() -> None:
    result = wanted(
        project="Medical",
        folder_template="{project}/Passport/{year}",
        name_template="{project} {name}",
    )

    assert result.filename == "scan.pdf"
    assert result.folder_parts == ("2025",)


@pytest.mark.parametrize(
    ("template", "filename", "expected"),
    [
        ("{name}", "CON.txt", "CON_.txt"),
        ("{project}", "a.txt", "Site A.txt"),
        ("{name}: final?", "a.PDF", "a final.PDF"),
        ("{name}...", "a.tar.gz", "a.tar.gz"),
        ("{name} {type}", ".env.local", ".env.local"),
        ("{date} {name}", "رپورٹ.docx", "2025-07-14 رپورٹ.docx"),
    ],
)
def test_names_windows_takes(template: str, filename: str, expected: str) -> None:
    assert wanted(filename, name_template=template, project="Site/A").filename == expected


def test_a_long_name_is_cut_and_keeps_its_ending() -> None:
    result = wanted("ک" * 120 + ".docx").filename

    assert result.endswith(".docx")
    assert len(result.encode()) <= 255


def test_an_empty_part_makes_no_folder() -> None:
    result = wanted(project="???", folder_template="{project}/{year}")

    assert result.folder_parts == ("2025",)


def test_no_templates_change_nothing() -> None:
    result = wanted(name_template=None)

    assert (result.filename, result.folder_parts, result.date_source) == ("scan.pdf", (), None)


@pytest.mark.parametrize(
    ("template", "folder"),
    [
        ("{who}", False),
        ("{name", False),
        ("a/{name}", False),
        ("/top", True),
        ("C:\\top", True),
        ("{year}/../x", True),
        ("{name}", True),
    ],
)
def test_templates_that_are_refused(template: str, folder: bool) -> None:
    assert template_error(template, folder=folder)


def test_templates_that_are_taken() -> None:
    assert template_error("{year}/{type}/{project} {month}", folder=True) is None
    assert template_error("{date} {name}", folder=False) is None


@pytest.mark.parametrize(
    "text",
    [
        "Due  Date: 5 March 2026",
        "Expiry\nDate: 5 March 2026",
        "Valid until\n  Date: 5 March 2026",
        "Date of birth\nDate: 5 March 1990",
        "پیدائش کی\nتاریخ: 5 مارچ 2026",  # noqa: RUF001
    ],
)
def test_a_label_parted_from_the_word_that_changes_it(text: str) -> None:
    assert document_date(text, TODAY) is None


@pytest.mark.parametrize("name_template", [NAME, "{name} {date}", "{year}-{month} {name}"])
def test_editing_a_file_later_does_not_add_the_new_date(name_template: str) -> None:
    first = wanted(name_template=name_template).filename
    later = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)

    again = wanted_name(first, "", later, name_template=name_template, today=TODAY)

    assert again.filename == first


def test_an_earlier_file_date_in_front_is_replaced_not_doubled() -> None:
    result = wanted("2024-01-01 scan.pdf", name_template="{date} {name}")

    assert result.filename == "2024-01-01 scan.pdf"
