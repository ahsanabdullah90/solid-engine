"""A bug report may be shown to others: no number, folder or name of this PC's owner is in it."""

from __future__ import annotations

import pytest

from app.config import REPO_ROOT
from app.services.incidents import redact_sensitive_text

PRIVATE = {
    "identity card": ("card 35201-1234567-1 on file", "35201"),
    "identity card, plain": ("CNIC 3520112345671", "3520112345671"),
    "IBAN": ("send to PK36SCBL0000001123456702", "1123456702"),
    "account number": ("account no 0123-456789012", "456789012"),
    "payment card": ("paid with 4111 1111 1111 1111", "1111 1111"),
    "passport": ("passport no AB1234567", "AB1234567"),
    "mobile": ("call 0300-1234567", "1234567"),
    "Windows path": (r"cannot open 'C:\Users\Sam Khan\Tax 2025\return.pdf'", "Sam Khan"),
    "Windows path, forward": ("cannot open D:/Family/Sam Khan/scan.jpg", "Khan"),
    "network path": (r"missing \\nas\Sam\will.docx", "will"),
    "Linux path": ("no such file: '/home/sam/clinic notes.txt'", "clinic"),
}


@pytest.mark.parametrize(("text", "secret"), PRIVATE.values(), ids=PRIVATE)
def test_nothing_private_survives(text: str, secret: str) -> None:
    cleaned = redact_sensitive_text(text)
    assert secret not in cleaned
    assert "[REDACTED" in cleaned or "[path]" in cleaned


def test_what_a_report_needs_is_kept() -> None:
    trace = f'File "{REPO_ROOT / "backend" / "app" / "main.py"}", line 42, in start'
    assert "main.py" in redact_sensitive_text(trace) and "line 42" in redact_sensitive_text(trace)
    assert redact_sensitive_text(r"cannot open 'C:\Data\a b.pdf'") == "cannot open '[path].pdf'"
    plain = "HTTP 500 from http://127.0.0.1:8000/api/assets after 3000 ms, 12 files"
    assert redact_sensitive_text(plain) == plain
