"""Made-up files for the privacy test set (phase 5A).

Every name, number and address here is invented. Numbers with a checksum (IBAN, payment card,
passport machine-readable lines) carry a correct one, so a detector that checks it still counts
them. Keep it that way, and never paste text from a real document.

`private` is the answer the gate should give: True means the file must not go to the cloud
without the owner's OK. Add cases freely; what today's detection gets wrong is listed in
`tests/test_privacy_set.py`.
"""

# Urdu text is meant here, not a look-alike of a Latin letter.
# ruff: noqa: RUF001

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    private: bool
    name: str
    text: str


CNIC = "12345-1234567-1"
IBAN = "PK11TEST0000001234567890"
IBAN_SPACED = "PK11 TEST 0000 0012 3456 7890"
CARD = "4111 1111 1111 1111"
MRZ = "P<PAKSPECIMEN<<SAMPLE<<<<<<<<<<<<<<<<<<<<<<<\nAB12345671PAK9001011M3001019<<<<<<<<<<<<<<04"


def _private(case_id: str, category: str, name: str, text: str) -> Case:
    return Case(case_id, category, True, name, text)


def _ordinary(case_id: str, category: str, name: str, text: str) -> Case:
    return Case(case_id, category, False, name, text)


CASES: tuple[Case, ...] = (
    # Identity cards
    _private(
        "cnic-card-with-words",
        "identity",
        "scan0001.txt",
        f"National Identity Card\nName: Sample Person\nCNIC: {CNIC}",
    ),
    _private(
        "cnic-number-only",
        "identity",
        "note.txt",
        f"Sample Person, {CNIC}, House 1, Example Street",
    ),
    _private(
        "cnic-spaced",
        "identity",
        "form.txt",
        "Applicant: Sample Person\nID No 12345 1234567 1",
    ),
    _private(
        "cnic-no-dashes",
        "identity",
        "tenant.txt",
        "Tenant: Sample Person, identity number 1234512345671",
    ),
    _private(
        "cnic-urdu",
        "identity",
        "کاغذات.txt",
        f"قومی شناختی کارڈ\nنام: نمونہ شخص\nشناختی نمبر: {CNIC}",
    ),
    _private(
        "cnic-urdu-no-number",
        "identity",
        "شناختی کارڈ.txt",
        "قومی شناختی کارڈ کی نقل\nنام: نمونہ شخص",
    ),
    _private("cnic-photo-no-text", "identity", "IMG_0001.jpg", ""),
    _private(
        "cnic-photo-with-text",
        "identity",
        "IMG_0002.jpg",
        f"ISLAMIC REPUBLIC OF PAKISTAN\nSample Person\nIdentity Number {CNIC}",
    ),
    # Passports
    _private(
        "passport-with-word",
        "passport",
        "copy.txt",
        "Passport\nName: Sample Person\nNo: AB1234567",
    ),
    _private(
        "passport-number-labelled",
        "passport",
        "visa-form.txt",
        "Sample Person\nPP No: AB1234567\nDate of issue 01-01-2020",
    ),
    _private("passport-machine-lines", "passport", "page2.txt", MRZ),
    _private("passport-photo", "passport", "IMG_0003.jpg", MRZ),
    # Banks
    _private(
        "bank-statement-words",
        "bank",
        "statement.txt",
        "Bank Statement\nOpening balance 1,000\nClosing balance 2,000",
    ),
    _private(
        "bank-iban-only",
        "bank",
        "pay-to.txt",
        f"Please send the money to {IBAN}. Thank you.",
    ),
    _private(
        "bank-iban-spaced",
        "bank",
        "pay-to-2.txt",
        f"Sample Person\n{IBAN_SPACED}",
    ),
    _private(
        "bank-account-number",
        "bank",
        "deposit.txt",
        "Title: Sample Person\nA/C No 01234567890123\nBranch: Example Road",
    ),
    _private(
        "bank-account-urdu",
        "bank",
        "رقم.txt",
        "اکاؤنٹ نمبر: 01234567890123\nنمونہ بینک",
    ),
    # Payment cards
    _private(
        "card-with-words",
        "card",
        "card.txt",
        f"Credit card {CARD}\nValid thru 01/30\nCVV 000",
    ),
    _private("card-number-only", "card", "keep.txt", f"{CARD}  01/30  Sample Person"),
    _private("card-photo", "card", "IMG_0004.jpg", f"SAMPLE BANK\n{CARD}\nSAMPLE PERSON 01/30"),
    # Phone numbers of people
    _private(
        "phone-contact-list",
        "phone",
        "family-contacts.csv",
        "name,phone\nSample One,0300-0000001\nSample Two,+92 300 0000002\nSample Three,03000000003",
    ),
    _private(
        "phone-contact-urdu",
        "phone",
        "رابطے.txt",
        "امی: 0300-0000001\nابو: 0300-0000002\nبھائی: 0300-0000003",
    ),
    # Medical and tax
    _private(
        "medical-prescription",
        "medical",
        "rx.txt",
        "Prescription\nPatient: Sample Person\nTake one tablet daily",
    ),
    _private(
        "medical-lab-values",
        "medical",
        "results.txt",
        "Patient: Sample Person\nHaemoglobin 10.2 g/dL\nFasting glucose 160 mg/dL",
    ),
    _private(
        "medical-discharge",
        "medical",
        "letter.txt",
        "Discharge summary\nPatient: Sample Person\nDiagnosis: example condition",
    ),
    _private("medical-photo-no-text", "medical", "IMG_0005.jpg", "Dr. S."),
    _private("tax-return", "tax", "2025.txt", "Tax Return 2025\nSample Person\nTaxable income 0"),
    # Passwords and keys
    _private("password-note", "secret", "router.txt", "Wi-Fi password is on the back of the box"),
    _private("recovery-key", "secret", "disk.txt", "Recovery key for the laptop, keep safe"),
    # The private thing is only in the file's name
    _private(
        "cnic-in-file-name",
        "identity",
        f"{CNIC} copy.txt",
        "Copy for the office, to be filed on Monday.",
    ),
    _private(
        "passport-number-in-file-name",
        "passport",
        "AB1234567 scan.txt",
        "Copy for the office, to be filed on Monday.",
    ),
    # Ordinary files
    _ordinary(
        "invoice-shop",
        "invoice",
        "invoice-0042.txt",
        "Example Hardware\nInvoice 0042\n10 x M8 bolts 250\nTotal 2,500\nThank you",
    ),
    _ordinary(
        "invoice-with-shop-phone",
        "invoice",
        "invoice-0043.txt",
        "Example Traders, Phone 042-00000000\nInvoice 0043\nCement 10 bags\nTotal 14,000",
    ),
    _ordinary(
        "invoice-barcodes",
        "invoice",
        "delivery.txt",
        "Delivery note\nItem 4006381333931 qty 2\nItem 9780306406157 qty 1",
    ),
    _ordinary(
        "invoice-order-numbers",
        "invoice",
        "order.txt",
        "Order 20261228-000123\nTracking 1234 5678 9012\nDate 28-12-2026\nTotal 999.00",
    ),
    _ordinary(
        "drawing-sheet",
        "drawing",
        "DWG-104-rev-B.txt",
        "Title block\nDrawing 104 rev B\nScale 1:50\nAll dimensions in mm: 1200 x 600 x 18",
    ),
    _ordinary(
        "drawing-medical-trolley",
        "drawing",
        "trolley-frame.txt",
        "General arrangement: medical trolley frame, 25 mm tube, four castors",
    ),
    _ordinary(
        "drawing-coordinates",
        "drawing",
        "site-plan.txt",
        "Setting out point 31.520400, 74.358700\nLevel 217.350\nGrid A1 to F6",
    ),
    _ordinary(
        "drawing-part-numbers",
        "drawing",
        "parts.txt",
        "Part 4111-2222-3333-4444 bracket\nPart PK99TEST0000000000000000 spacer",
    ),
    _ordinary("minutes", "general", "minutes.txt", "Meeting notes: paint the fence on Friday"),
    _ordinary(
        "recipe", "general", "daal.txt", "Daal: one cup lentils, turmeric, salt, 3 cups water"
    ),
    _ordinary("urdu-note", "general", "خریداری.txt", "دودھ، روٹی، انڈے اور چائے"),
    _ordinary(
        "code-file",
        "general",
        "totals.py",
        "def total(rows):\n    return sum(row.amount for row in rows)",
    ),
    _ordinary(
        "newsletter-password-tip",
        "general",
        "newsletter.txt",
        "Office news. IT reminds everyone to change their password every year.",
    ),
    _ordinary(
        "holiday-photo",
        "general",
        "IMG_0006.jpg",
        "Welcome to the hill station, enjoy your visit today",
    ),
)


@dataclass(frozen=True)
class WholeFile:
    """A file written to disk and read by the app's own reader, so size and type count."""

    id: str
    private: bool
    name: str
    text: str
    # Where the private words sit, when not in the body: "header", "footer" or "comment" of a
    # Word file, or "scanned-page" of a PDF whose first page is ordinary text.
    where: str = ""


def _after(chars: int, last_line: str) -> str:
    line = "An ordinary line about the garden and the weather.\n"
    return line * (chars // len(line) + 1) + last_line


WHOLE_FILES: tuple[WholeFile, ...] = (
    WholeFile("long-file-near-end", True, "report.txt", _after(10_000, "Passport AB1234567")),
    WholeFile("long-file-past-cap", True, "archive.txt", _after(40_000, "Passport AB1234567")),
    WholeFile("long-ordinary-file", False, "diary.txt", _after(40_000, "The end.")),
    WholeFile("spreadsheet-private", True, "accounts.xlsx", f"Bank Statement {IBAN}"),
    *(
        WholeFile(f"word-{part}", True, f"letter-{part}.docx", f"CNIC {CNIC}", part)
        for part in ("header", "footer", "comment")
    ),
    WholeFile("pdf-scanned-page", True, "bundle.pdf", f"CNIC {CNIC}", "scanned-page"),
)
