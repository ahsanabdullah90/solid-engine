"""Names at the edges: Urdu, very long, Windows' reserved words, empty templates."""

from datetime import UTC, date, datetime

import pytest

from app.services.naming import document_date, wanted_name

CHANGED = datetime(2025, 7, 14, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 30)


def wanted(filename: str = "scan.pdf", text: str = "", **kwargs):
    kwargs.setdefault("today", TODAY)
    return wanted_name(filename, text, CHANGED, **kwargs)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        # Urdu and Arabic figures, written as escapes so they cannot be mistaken for others.
        ("تاریخ: \u06f5 مارچ \u06f2\u06f0\u06f2\u06f6", date(2026, 3, 5)),
        ("Date: \u0662\u0660\u0662\u0666-\u0660\u0663-\u0660\u0665", date(2026, 3, 5)),
        ("Date: 29 February 2024", date(2024, 2, 29)),
        ("Date: 29 February 2025", None),
    ],
)
def test_dates_in_urdu_figures_and_the_leap_day(text: str, day: date | None) -> None:
    assert document_date(text, TODAY) == day


def test_an_urdu_name_and_project_are_kept() -> None:
    result = wanted(
        "کرایہ نامہ.pdf",
        name_template="{project} {name}",
        folder_template="{project}/{year}",
        project="گھر",
    )

    assert result.filename == "گھر کرایہ نامہ.pdf"
    assert result.folder_parts == ("گھر", "2025")


@pytest.mark.parametrize("reserved", ["CON", "prn", "Aux", "nul", "com1", "LPT9", "com¹", "lpt³"])
def test_a_reserved_word_never_becomes_a_name_or_a_folder(reserved: str) -> None:
    result = wanted(name_template="{project}", folder_template="{project}", project=reserved)

    assert result.filename == f"{reserved}_.pdf"
    assert result.folder_parts == (f"{reserved}_",)


@pytest.mark.parametrize("project", ["Plans.", "Plans   ", "Plans. . ."])
def test_dots_and_spaces_at_the_end_are_dropped(project: str) -> None:
    result = wanted(name_template="{project}", folder_template="{project}", project=project)

    assert result.filename == "Plans.pdf" and result.folder_parts == ("Plans",)


@pytest.mark.parametrize("name_template", ["{project}", "{project} {project}", "{project}_-_"])
def test_a_template_whose_fields_are_all_empty_keeps_the_name(name_template: str) -> None:
    result = wanted(name_template=name_template, folder_template="{project}/{project}")

    assert result.filename == "scan.pdf" and result.folder_parts == ()


def test_a_very_long_project_is_cut_to_a_name_windows_takes() -> None:
    result = wanted(
        name_template="{project} {name}", folder_template="{project}", project="ڈ " * 400
    )

    assert result.filename.endswith(".pdf") and len(result.filename.encode()) <= 255
    assert all(len(p.encode()) <= 255 and not p.endswith((" ", ".")) for p in result.folder_parts)
