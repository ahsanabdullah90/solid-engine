"""Fixed sample texts with the answers the privacy detection gave before it moved into the core.

The patterns are a safety part (AGENTS.md section 8, rule 4): a change in any answer here means a
file may now be treated differently. Every sample is made up.
"""

from __future__ import annotations

import pytest

from app.services.privacy import detect_sensitivity

# (full path, file name, text, folder is local-only, expected)
SAMPLES = [
    # every pattern, found in the text
    ("/d/a.txt", "a.txt", "scan of my Passport", False, True),
    ("/d/a.txt", "a.txt", "CNIC 00000-0000000-0", False, True),
    ("/d/a.txt", "a.txt", "issued by NADRA", False, True),
    ("/d/a.txt", "a.txt", "SSN on file", False, True),
    ("/d/a.txt", "a.txt", "Social Security card", False, True),
    ("/d/a.txt", "a.txt", "social-security", False, True),
    ("/d/a.txt", "a.txt", "socialsecurity", False, True),
    ("/d/a.txt", "a.txt", "IBAN and account", False, True),
    ("/d/a.txt", "a.txt", "routing number 000", False, True),
    ("/d/a.txt", "a.txt", "Bank_Statement March", False, True),
    ("/d/a.txt", "a.txt", "bankstatement", False, True),
    ("/d/a.txt", "a.txt", "annual tax return", False, True),
    ("/d/a.txt", "a.txt", "Medical history", False, True),
    ("/d/a.txt", "a.txt", "a prescription for glasses", False, True),
    ("/d/a.txt", "a.txt", "lab report", False, True),
    ("/d/a.txt", "a.txt", "the wifi password", False, True),
    ("/d/a.txt", "a.txt", "recovery key below", False, True),
    ("/d/a.txt", "a.txt", "PRIVATE KEY", False, True),
    # found in the file name or the folder, not only the text
    ("/d/x.pdf", "passport.pdf", "", False, True),
    ("/home/medical/x.pdf", "x.pdf", "", False, True),
    # far past the start of a long text
    ("/d/a.txt", "a.txt", "garden " * 5000 + "iban", False, True),
    # a local-only folder is private whatever the text says
    ("/d/a.txt", "a.txt", "meeting notes about the fence", True, True),
    ("", "", "", True, True),
    # ordinary content
    ("/d/a.txt", "a.txt", "meeting notes about the garden fence", False, False),
    ("/d/invoice.pdf", "invoice.pdf", "invoice for two chairs", False, False),
    ("/d/drawing.png", "drawing.png", "floor plan, first storey", False, False),
    ("/d/a.txt", "a.txt", "pass the port and the report", False, False),
    ("", "", "", False, False),
]


@pytest.mark.parametrize(("path", "name", "text", "local_only", "expected"), SAMPLES)
def test_the_answers_have_not_changed(
    path: str, name: str, text: str, local_only: bool, expected: bool
) -> None:
    assert detect_sensitivity(path, name, text, local_only) is expected


def test_the_old_import_is_the_same_function() -> None:
    from app.modules.sorting import nodes

    assert nodes.detect_sensitivity is detect_sensitivity
