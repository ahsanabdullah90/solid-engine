"""The privacy check knows ID, account and card numbers, not only the words beside them.

Every number here is made up or a published specimen.
"""

from __future__ import annotations

import time

import pytest

from app.services.privacy import detect_sensitivity, is_text_sensitive

FOUND = {
    "identity number with dashes": "Holder: 12345-1234567-1",
    "identity number with spaces": "12345 1234567 1",
    "identity number with long dashes": "12345\u20131234567\u20131",
    "identity number in Urdu digits": "۱۲۳۴۵-۱۲۳۴۵۶۷-۱",  # noqa: RUF001
    "identity number in Arabic digits": "١٢٣٤٥-١٢٣٤٥٦٧-١",  # noqa: RUF001
    "plain identity number beside its word": "ID card no. 1234512345671",
    "plain identity number beside the Urdu word": "شناختی 1234512345671",
    "Urdu words for identity card": "میرا شناختی کارڈ",
    "Urdu words for account number": "اکاؤنٹ نمبر",
    "Urdu word for passport": "پاسپورٹ",
    "passport number beside its label": "PP No: AB1234567",
    "machine-readable passport line": "L898902C36UTO7408122F1204159ZE184226B<<<<<10",
    "bank account number": "PK36SCBL0000001123456702",
    "spaced bank account number": "GB82 WEST 1234 5698 7654 32",
    "account number beside its word": "A/C No. 0012-3456789-01",
    "card number": "4111 1111 1111 1111",
    "card number with dashes": "4111-1111-1111-1111",
    "card number of fifteen digits": "3782 822463 10005",
    "three mobile numbers": "Ali 0300-1234567, Sara +92 321 7654321, Umar 0333 1112223",
    "cloud access key": "AKIA" + "ABCDEFGHIJKLMNOP",
    "code host token": "gh" + "p_" + "a1" * 18,
    "model service key": "sk-" + "ant-" + "abcdefgh" * 4,
    "key header": "-----BEGIN OPENSSH PRIVATE KEY-----",
    "lab values": "Haemoglobin 13.2 g/dL",
    "discharge summary": "Discharge Summary",
}

NOT_FOUND = {
    "barcode": "Item 4006381333931, two boxes",
    "order number": "Order 1234567890123456 shipped",
    "card-like number that fails its check": "4111 1111 1111 1112",
    "IBAN that fails its check": "PK00SCBL0000001123456702",
    "part number with zeros inside": "Part AB00 0000 0000 0000",
    "passport line that fails its check": "L898902C30UTO7408120F1204150ZE184226B<<<<<10",
    "one phone on an invoice": "Call us: 0300-1234567",
    "the same phone three times": "0300-1234567 / 0300 1234567 / +92 300 1234567",
    "dates and money": "Invoice 2026-12-28, total 1,250,000.00 PKR, 12 items",
    "the word account alone": "Please create an account to continue.",
    "an ordinary letter": "The roses in the garden did well this year.",
}

# The words that already kept a file local. Each one still does.
OLD_WORDS = (
    "passport",
    "CNIC",
    "NADRA",
    "SSN",
    "social security",
    "IBAN",
    "routing number",
    "bank statement",
    "tax return",
    "medical",
    "prescription",
    "lab report",
    "password",
    "recovery key",
    "private_key",
)


@pytest.mark.parametrize("text", FOUND.values(), ids=FOUND.keys())
def test_found(text: str) -> None:
    assert is_text_sensitive(text)
    assert is_text_sensitive(f"Some notes.\n{text}\nMore notes.")


@pytest.mark.parametrize("text", NOT_FOUND.values(), ids=NOT_FOUND.keys())
def test_not_found(text: str) -> None:
    assert not is_text_sensitive(text)


@pytest.mark.parametrize("word", OLD_WORDS)
def test_every_old_word_is_still_found(word: str) -> None:
    assert is_text_sensitive(f"The {word} is here")


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.local",
        "prod.env",
        "PROD.ENV",
        "server.pem",
        "site.key",
        "login.ppk",
        "store.pfx",
        "store.p12",
        "vault.kdbx",
        "app.jks",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa.pub",
        "wallet.dat",
    ],
)
def test_a_file_made_to_hold_secrets_is_private_by_its_name(name: str) -> None:
    assert detect_sensitivity("", name, "", False)
    assert detect_sensitivity(f"C:\\work\\site\\{name}", "", "", False)
    assert detect_sensitivity(f"/srv/site/{name}", name, "PORT=80", False)


@pytest.mark.parametrize(
    "name",
    ["keyboard.txt", "monkey.md", "environment.md", "env.py", "key.txt", "id_rsample.txt"],
)
def test_a_name_that_only_looks_alike_is_ordinary(name: str) -> None:
    assert not detect_sensitivity(f"/srv/site/{name}", name, "Some words.", False)


@pytest.mark.parametrize(
    "odd",
    [
        "1" * 32_000,
        "1 " * 16_000,
        "1-" * 16_000,
        "- " * 16_000,
        "PK11 " * 6_400,
        "PK11" * 8_000,
        "account " * 4_000,
        "account 1" + " " * 32_000,
        "id " * 10_000,
        "A<" * 16_000,
        "0300" * 8_000,
        "۱-" * 16_000,  # noqa: RUF001
        ".env." * 6_400,
        "\\a.key" * 5_000 + "x",
    ],
    ids=lambda odd: repr(odd[:8]),
)
def test_odd_input_takes_no_long_time(odd: str) -> None:
    start = time.perf_counter()
    detect_sensitivity(odd, odd, odd, False)
    assert time.perf_counter() - start < 1.0
