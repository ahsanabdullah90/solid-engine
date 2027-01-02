from __future__ import annotations

import asyncio
import hashlib
import os
import re
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Asset, WatchedRoot
from app.services.readers.kinds import is_not_a_picture
from app.services.storage_places import is_inside

# The same things in Urdu, written the plain way (_written_plainly). A space stands for a space,
# a joining mark in a file name, or nothing: both spellings are used.
# These are found anywhere, also with letters attached.
_URDU_ANYWHERE = (
    "شناختی (?:کارڈ|نمبر)", "اکا[ؤو]نٹ نمبر", "کھاتہ نمبر", "پاس پورٹ",
)  # fmt: skip
# These are whole words only, so that ordinary words do not match.
_REPORT = "رپورٹ(?:س|یں)?"
_SLIP = "سلپ(?:س|یں)?"
_URDU_WORDS = (
    "پاس ورڈ", "پاس ورڈز", "پاس کوڈ", "پن کوڈ", "پن نمبر", "خفیہ کوڈ", "خفیہ نمبر",
    "او ٹی پی", "سی وی وی", "ریکوری کوڈ", "نادرا", "سی این آئی سی",
    "سوشل سیکیورٹی نمبر", "سوشل سکیورٹی نمبر", "آئی بین نمبر", "آئی بی اے این",
    "روٹنگ نمبر", "بینک اسٹیٹمنٹ", "بینک سٹیٹمنٹ", "کریڈٹ کارڈ نمبر", "ڈیبٹ کارڈ نمبر",
    "ٹیکس ریٹرن(?:ز)?", "ٹیکس گوشوارہ", "ٹیکس گوشوارے", "ٹیکس نمبر", "این ٹی این",
    f"سیلری {_SLIP}", f"تنخواہ (?:کی )?{_SLIP}", f"پے {_SLIP}",
    f"میڈیکل {_REPORT}", f"طبی {_REPORT}", f"لیب {_REPORT}", f"لیبارٹری {_REPORT}",
    f"بلڈ {_REPORT}", f"خون کی {_REPORT}", "طبی (?:نسخہ|نسخے)", "ڈاکٹر (?:کا|کے) (?:نسخہ|نسخے)",
    "ڈسچارج سمری", f"ڈسچارج {_REPORT}", "ہیموگلوبن", "فاسٹنگ گلوکوز", "فاسٹنگ شوگر",
)  # fmt: skip
# Urdu letters and the marks written on them; not Urdu digits or punctuation.
_URDU_LETTER = "[\\u0621-\\u065f\\u0671-\\u06d3\\u06d5]"


def _either_spelling(words: tuple[str, ...]) -> str:
    return "|".join(word.replace(" ", r"[\s_.-]{0,2}") for word in words)


SENSITIVE_PATTERNS = re.compile(
    r"(passport|cnic|nadra|ssn|social.?security|iban|routing.?number|bank.?statement|"
    r"tax.?return|medical|prescription|lab.?report|password|recovery.?key|private.?key|"
    r"discharge.?summary|ha?emoglobin|fasting.?glucose|salary.?slip|pay.?slip|tax.?number|"
    r"(?<![a-z])(?:otp|pin.?code|pin.?number)(?![a-z])|"
    r"(?<![a-z])(?:passwd|pwd|passphrase|passcode|cvv2?|cvc2?)(?![a-z])|"
    rf"{_either_spelling(_URDU_ANYWHERE)}|"
    rf"(?<!{_URDU_LETTER})(?:{_either_spelling(_URDU_WORDS)})(?!{_URDU_LETTER}))",
    re.IGNORECASE,
)
# Files that exist to hold secrets: private by their name alone, whatever is in them.
SECRET_FILE_NAMES = re.compile(
    # these kinds of file, also with a tail such as ".bak"
    r"\.(?:env|pem|key|ppk|pfx|p12|kdbx|jks|ovpn|gpg)(?:\.[^\\/]*)?$"
    r"|(?<![^\\/])"  # the start of a name
    r"(?:id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?(?:[._-][^\\/]*)?"
    r"|(?:\.env(?:\.[^\\/]*)?|\.npmrc|[._]netrc|\.pgpass|\.git-credentials|credentials(?:\.json)?"
    r"|secrets\.(?:json|ya?ml|toml)|rclone\.conf|wallet\.dat)(?:\.(?:bak|old|orig|save|txt)|~)?)$",
    re.IGNORECASE,
)

# A file or folder can be named by a passport number alone ("AB1234567 scan.txt"). In a name
# two letters and seven digits are enough; in text a word beside them is needed.
_PASSPORT_IN_NAME = re.compile(r"(?<![^\W_])[a-z]{2}[ -]?\d{7}(?![^\W_])", re.IGNORECASE)

# Text is compared after every kind of digit, dash, space and Urdu letter is written one way,
# and the invisible characters that can sit inside a word or number are taken out.
_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"
_SPACES = "\u00a0\u2007\u2009\u202f\t"
_INVISIBLE = "\u00ad\u0640\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"
_PLAIN = {
    **{chr(0x0660 + n): str(n) for n in range(10)},  # Arabic digits
    **{chr(0x06F0 + n): str(n) for n in range(10)},  # Urdu and Persian digits
    **dict.fromkeys(_DASHES, "-"),
    **dict.fromkeys(_SPACES, " "),
    **dict.fromkeys(_INVISIBLE, ""),
    # Urdu typed with an Arabic keyboard
    "\u0643": "\u06a9",
    "\u064a": "\u06cc",
    "\u0649": "\u06cc",
    "\u0647": "\u06c1",
}
_DIGITS = re.compile(r"\d+")
# Between the groups of an identity number: a space, or one or two of - _ . with spaces around.
_BETWEEN = r"(?: {0,2}[-_.]{1,2} {0,2}| )"
_CNIC = re.compile(rf"(?<!\d)\d{{5}}{_BETWEEN}\d{{7}}{_BETWEEN}\d(?!\d)")
# Thirteen digits alone may be a barcode: they count beside a word that says what they are,
# on the same line or the next one.
_CNIC_PLAIN = re.compile(
    r"(?:\bid\b|identity|cnic|\bnic\b|شناختی)[^\d\n]{0,30}(?:\n[ \r\n]{0,4})?(?<!\d)\d{13}(?!\d)",
    re.IGNORECASE,
)
_PASSPORT = re.compile(
    r"\bpp\s{0,3}(?:no\b|number\b|#)\.?\s{0,3}[:#-]?\s{0,3}[a-z]{1,2}\d{7}(?!\d)", re.IGNORECASE
)
_ACCOUNT = re.compile(
    r"(?:\ba/c|\baccount\b|\bacct\b|\bacc\b\.?)(?:\s{0,3}(?:no\b|number\b|num\b|#)\.?)?"
    r"(?:\s{1,3}is\b)?\s{0,3}[:#-]?\s{0,3}\d(?:[ -]?\d){7,23}",
    re.IGNORECASE,
)
_CARD = re.compile(
    r"(?<![A-Za-z0-9])(?:[2-6]\d{3}([ -]?)\d{4}\1\d{4}\1\d{4}|3[47]\d{2}[ -]?\d{6}[ -]?\d{5})(?!\d)"
)
_IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]{4}){2,7}(?:[ -]?[A-Z0-9]{1,3})?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_IBAN_LENGTHS = {
    "AE": 23, "AT": 20, "BE": 16, "BH": 22, "CH": 21, "DE": 22, "DK": 18, "ES": 24, "FR": 27,
    "GB": 22, "IE": 22, "IT": 27, "KW": 30, "NL": 18, "NO": 15, "PK": 24, "PL": 28, "QA": 29,
    "SA": 24, "SE": 24, "TR": 26,
}  # fmt: skip
# The second machine-readable line of a passport, which carries its own check digits.
_PASSPORT_LINE = re.compile(
    r"(?<![A-Z0-9<])([A-Z0-9<]{9})(\d)[A-Z<]{3}(\d{6})(\d)[MFX<](\d{6})(\d)"
    r"[A-Z0-9<]{14}[0-9<]\d(?![A-Z0-9<])"
)
_MOBILE = re.compile(r"(?<![\d+])(?:\+92|0092|\(?0)[ -]?\(?3\d{2}\)?[ -]?\d{3}[ -]?\d{4}(?!\d)")
_MOBILES_THAT_MAKE_A_LIST = 3
_KEY_STARTS = ("AKIA", "gh", "sk-", "AIza", "xox")
_KEY = re.compile(
    r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|sk-(?:ant|proj)-[A-Za-z0-9_-]{20,}"
    r"|sk-[A-Za-z0-9]{32,}|AIza[0-9A-Za-z_-]{30,}|xox[a-z]-[A-Za-z0-9-]{10,})"
)


def _written_plainly(text: str) -> str:
    if not text.isascii():
        for odd, plain in _PLAIN.items():
            if odd in text:
                text = text.replace(odd, plain)
    return text


def _only_digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def _is_card(found: str) -> bool:
    """The Luhn check that card numbers pass."""
    total = 0
    for place, digit in enumerate(reversed(_only_digits(found))):
        value = int(digit) * (1 + place % 2)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _is_iban(found: str) -> bool:
    """The mod-97 check that bank account numbers (IBAN) pass."""
    compact = found.replace(" ", "").replace("-", "")
    country = compact[:2].upper()
    if not compact[:2].isupper() and country not in _IBAN_LENGTHS:
        return False  # small letters count only for a country we know
    compact = compact[: _IBAN_LENGTHS.get(country, len(compact))].upper()  # words may follow it
    if not 15 <= len(compact) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in compact[4:] + compact[:4])) % 97 == 1


def _checks_out(field: str, digit: str) -> bool:
    total = sum((0 if c == "<" else int(c, 36)) * (7, 3, 1)[i % 3] for i, c in enumerate(field))
    return total % 10 == int(digit)


def holds_private_number(text: str) -> bool:
    """True if the text holds an ID, passport, account or card number, a key or a phone list."""
    if any(start in text for start in _KEY_STARTS) and _KEY.search(text):
        return True
    # Each further look is made only when the text holds a run of digits long enough for it.
    longest = max(map(len, _DIGITS.findall(text)), default=0)
    if longest < 3:
        return False
    if any(_is_iban(found.group()) for found in _IBAN.finditer(text)):
        return True
    lowered = text.lower()
    if ("acc" in lowered or "a/c" in lowered) and _ACCOUNT.search(text):
        return True
    if longest >= 4 and any(_is_card(found.group()) for found in _CARD.finditer(text)):
        return True
    if longest < 7:
        return False
    if _CNIC.search(text) or _PASSPORT.search(text):
        return True
    if longest >= 13 and _CNIC_PLAIN.search(text):
        return True
    if "<<" in text and any(
        _checks_out(m[1], m[2]) and _checks_out(m[3], m[4]) and _checks_out(m[5], m[6])
        for m in _PASSPORT_LINE.finditer(text)
    ):
        return True
    mobiles: set[str] = set()
    for found in _MOBILE.finditer(text):
        mobiles.add(_only_digits(found.group())[-10:])
        if len(mobiles) >= _MOBILES_THAT_MAKE_A_LIST:
            return True
    return False


def hide_private_numbers(text: str) -> str:
    """The text with every number and key the gate knows replaced, for text shown to others."""
    text = _written_plainly(text)
    patterns: tuple[tuple[re.Pattern[str], Callable[[str], bool] | None], ...] = (
        (_KEY, None),
        (_IBAN, _is_iban),
        (_ACCOUNT, None),
        (_CARD, _is_card),
        (_CNIC, None),
        (_CNIC_PLAIN, None),
        (_PASSPORT, None),
        (_PASSPORT_IN_NAME, None),  # shown to others, two letters and seven digits are enough
        (_PASSPORT_LINE, None),
        (_MOBILE, None),
    )
    for pattern, is_real in patterns:
        text = pattern.sub(partial(_hidden, is_real=is_real), text)
    return text


def _hidden(found: re.Match[str], *, is_real: Callable[[str], bool] | None) -> str:
    return "[REDACTED_NUMBER]" if is_real is None or is_real(found[0]) else found[0]


def is_text_sensitive(text: str) -> bool:
    """True if a sensitive word or number appears anywhere in the text (no length limit)."""
    text = _written_plainly(text)
    return bool(SENSITIVE_PATTERNS.search(text)) or holds_private_number(text)


def is_name_sensitive(text: str) -> bool:
    """For a name, a keyword or a question: a passport number alone counts, as in a file name."""
    return is_text_sensitive(text) or bool(_PASSPORT_IN_NAME.search(_written_plainly(text)))


@dataclass(frozen=True)
class GateAnswer:
    """What the privacy gate said about content that is about to go to a cloud model.

    Built only where the gate's rules have been applied (`tests/test_one_cloud_door.py`).
    """

    private: bool
    # True only where `checked_picture` gave the very bytes that are sent.
    picture_checked: bool = False


def cloud_filename(name: str) -> str:
    """File name only, for cloud payloads: folders and the user's name are removed."""
    base = Path(name.replace("\\", "/")).name
    user = Path.home().name
    if user and len(user) >= 3:
        base = re.sub(re.escape(user), "[user]", base, flags=re.IGNORECASE)
    return base


CONSENT_NOTIFY_KEY = "solid_engine:cloud_consent:notified"
CONSENT_NOTIFY_SECONDS = 600


def needs_cloud_consent(ext: str | None, text: str, min_chars: int) -> bool:
    """An image whose readable text is too short to check for private content."""
    from app.services.extractors import IMAGE_EXTENSIONS

    return (ext or "").lower() in IMAGE_EXTENSIONS and len(text.strip()) < min_chars


async def _notify_consent_needed() -> None:
    """One live notification per window, so a batch of photos does not flood the screen."""
    from redis.asyncio import Redis

    from app.config import settings
    from app.services.event_bus import publish_event

    try:
        client = Redis.from_url(settings.redis_url, decode_responses=True)
        first = await client.set(CONSENT_NOTIFY_KEY, "1", nx=True, ex=CONSENT_NOTIFY_SECONDS)
        await client.aclose()
    except Exception:
        return
    if first:
        await publish_event(
            "CLOUD_CONSENT_NEEDED",
            "Some files need your OK before they go to Claude",
            "Open Inbox & Smart Rules to decide. Nothing has been sent.",
            severity="warning",
        )


async def cloud_consent_block(db: AsyncSession, asset: Asset) -> bool:
    """True if this file must not go to the cloud yet: it cannot be checked and has no approved send.

    An approval counts only for the file as it was when the owner was asked; a changed file is
    asked about again. Opens one CLOUD_SEND proposal per file (if none is waiting) and sends one
    notification per window.
    """
    from app.config import settings
    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus
    from app.services.approvals import file_fingerprint, proposal_is_stale
    from app.services.hashing import openable_path

    if not needs_cloud_consent(
        asset.ext, asset.extracted_text_preview or "", settings.cloud_consent_min_text_chars
    ):
        return False
    base = (
        ActionProposal.asset_id == asset.id,
        ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
    )
    approved = await db.scalar(
        select(ActionProposal)
        .where(*base, ActionProposal.status == ProposalStatus.APPROVED)
        .order_by(ActionProposal.decided_at.desc())
        .limit(1)
    )
    if approved is not None:
        if not await asyncio.to_thread(openable_path(asset.full_path).is_file):
            return True  # not reachable now: nothing is sent and the approval is kept
        if not await proposal_is_stale(approved, asset):
            return False
        approved.status = ProposalStatus.OUT_OF_DATE
        await db.commit()
    kept_local = await db.scalar(
        select(ActionProposal.id)
        .where(*base, ActionProposal.status == ProposalStatus.REJECTED)
        .limit(1)
    )
    if kept_local is not None:
        return True
    waiting = await db.scalar(
        select(ActionProposal.id)
        .where(*base, ActionProposal.status == ProposalStatus.PROPOSED)
        .limit(1)
    )
    if waiting is None:
        if await in_private_folder(db, asset):
            return True  # a private folder is never asked about: nothing of it is sent
        db.add(
            ActionProposal(
                asset_id=asset.id,
                action_type=ProposalActionType.CLOUD_SEND,
                status=ProposalStatus.PROPOSED,
                payload={
                    "filename": cloud_filename(asset.filename),
                    **await file_fingerprint(asset),
                },
                reason="This image has too little readable text to check for private content.",
            )
        )
        await db.commit()
        await _notify_consent_needed()
    return True


async def private_folders(db: AsyncSession) -> list[str]:
    """Where the private watched folders are, ready for `lies_in`."""
    from app.db.models import WatchedRoot

    query = select(WatchedRoot.root_path).where(WatchedRoot.local_only.is_(True))
    return folder_forms(list(await db.scalars(query)))


def _plain_form(path: str) -> str:
    """Without Windows' long-path start, which names the same place."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


def _written_forms(path: str | Path) -> set[str]:
    """As written, and with links and mapped drives followed. Windows takes no notice of case."""
    plain = _plain_form(str(path))
    return {
        os.path.normcase(_plain_form(form))
        for form in (os.path.normpath(plain), os.path.realpath(plain))
    }


EVERYTHING = ""  # stands for a folder that cannot be compared: it holds every path


def folder_forms(folders: Iterable[str | Path]) -> list[str]:
    """The folders' written forms, worked out once for any number of files."""
    forms: set[str] = set()
    for folder in folders:
        try:
            forms |= _written_forms(folder)
        except (OSError, ValueError):
            forms.add(EVERYTHING)
    return sorted(forms)


def lies_in(full_path: str, folders: Sequence[str]) -> bool:
    """True if any of the folders (from `folder_forms`) holds the path, by whole folder names.

    A path that cannot be compared counts as held: what cannot be checked stays here.
    """
    if not folders:
        return False
    if EVERYTHING in folders:
        return True
    try:
        files = _written_forms(full_path)
    except (OSError, ValueError):
        return True
    for held in folders:
        start = held.rstrip(os.sep) + os.sep
        if any(file == held or file.startswith(start) for file in files):
            return True
    return False


RELEASED = "INTAKE_RELEASED"  # the audit entry of a file the owner released by name
_ASKED_AT_ONCE = 500


async def held_here(db: AsyncSession, assets: Sequence[Any]) -> set[uuid.UUID]:
    """Which of these files stay on this computer wherever their folder is: sealed in the vault
    or opened from it, or a copy of a private file."""
    return await _of_the_vault(db, assets) | await _held_by_a_copy(db, assets)


async def _of_the_vault(db: AsyncSession, assets: Sequence[Any]) -> set[uuid.UUID]:
    """Files that were sealed, and what was opened from the vault: they were sealed to protect
    them. Opened files are known by their record, and by the path written down before they
    were written, which holds them also after a cut."""
    from app.db.models import AuditLog
    from app.db.models_vault import VaultItem

    if not assets:
        return set()
    ids = [a.id for a in assets]
    sealed = await db.scalars(select(VaultItem.asset_id).where(VaultItem.asset_id.in_(ids)))
    found = {asset_id for asset_id in sealed if asset_id is not None}
    opened = AuditLog.details["opened_asset_id"].astext
    written = ("VAULT_UNSEAL", "VAULT_UNSEAL_PENDING")
    paths = [a.full_path for a in assets]
    entries = await db.execute(
        select(opened, AuditLog.dest_path, AuditLog.action_type).where(
            AuditLog.action_type.in_((*written, "VAULT_UNSEAL_NOT_DONE")),
            or_(opened.in_([str(i) for i in ids]), AuditLog.dest_path.in_(paths)),
        )
    )
    by_id: set[str] = set()
    by_path: set[str] = set()
    for asset_id, dest, action in entries.all():
        by_id.add(asset_id)
        if action in written:
            by_path.add(dest)
    found |= {a.id for a in assets if str(a.id) in by_id or a.full_path in by_path}
    return found | await _noted_as_copies(db, ids)


async def marked_to_stay(db: AsyncSession, assets: Sequence[Any]) -> set[uuid.UUID]:
    """Files held by what is written down about them, which no release of one file lifts."""
    return await _of_the_vault(db, assets)


HELD_AS_COPY = "HELD_AS_COPY"  # the audit entry that keeps a copy held, whatever it holds later


async def _noted_as_copies(db: AsyncSession, asset_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    from app.db.models import AuditLog

    of = AuditLog.details["asset_id"].astext
    query = select(of).where(
        AuditLog.action_type == HELD_AS_COPY, of.in_([str(i) for i in asset_ids])
    )
    return {uuid.UUID(found) for found in await db.scalars(query)}


def _record_columns() -> tuple[Any, ...]:
    return (
        Asset.id,
        Asset.root_id,
        Asset.size_bytes,
        Asset.fast_hash,
        Asset.sha256,
        Asset.full_path,
        Asset.filename,
        Asset.extracted_text_preview,
        Asset.private_found,
    )


def _content_tests(assets: Sequence[Any]) -> list[Any]:
    quick = [(a.size_bytes, a.fast_hash) for a in assets if a.size_bytes and a.fast_hash]
    tests = [tuple_(Asset.size_bytes, Asset.fast_hash).in_(quick)] if quick else []
    if whole := [a.sha256 for a in assets if a.size_bytes and a.sha256 and not a.fast_hash]:
        tests.append(Asset.sha256.in_(whole))
    return tests


async def note_held_copies(db: AsyncSession, assets: Sequence[Any]) -> None:
    """Write down which of these files, and of the files holding the same content, are held as
    copies of a private file. From then on a file stays held when it is edited, and when the
    private one is gone. A file private for its own folder needs no note: it follows the folder.

    Called whenever a file is listed, and before what is known of its content is replaced.
    Does not commit.
    """
    tests = _content_tests(assets)
    if not tests:
        return
    same = (await db.execute(select(*_record_columns()).where(or_(*tests)))).all()
    ids = {a.id for a in assets}
    if all(row.id in ids for row in same) and len(same) < 2:
        return  # nothing else holds this content
    await _note(db, same)


async def _note(db: AsyncSession, rows: Sequence[Any]) -> None:
    from app.db.models import AuditLog, WatchedRoot

    held = await _held_by_a_copy(db, rows)
    held -= await _noted_as_copies(db, list(held)) if held else set()
    if not held:
        return
    open_roots = set(
        await db.scalars(
            select(WatchedRoot.id).where(
                WatchedRoot.local_only.is_(False), WatchedRoot.is_intake.is_(False)
            )
        )
    )
    folders = await private_folders(db)
    for row in rows:
        if row.id in held and row.root_id in open_roots and not lies_in(row.full_path, folders):
            held.discard(row.id)
            details = {"asset_id": str(row.id), "filename": row.filename}
            db.add(AuditLog(action_type=HELD_AS_COPY, reversible=False, details=details))
    await db.flush()


COPIES_NOTED_KEY = "held_copies_noted"


async def note_copies_on_record(db: AsyncSession) -> None:
    """Once: the copies the app already has are noted, from the fingerprints on record. Commits.

    No file is opened.
    """
    from app.db.models_system import AppSetting

    if await db.get(AppSetting, COPIES_NOTED_KEY) is not None:
        return
    query = select(*_record_columns()).order_by(Asset.id)
    last: uuid.UUID | None = None
    while True:
        batch = query if last is None else query.where(Asset.id > last)
        rows = (await db.execute(batch.limit(_ASKED_AT_ONCE))).all()
        if not rows:
            break
        await _note(db, rows)
        await db.commit()
        last = rows[-1].id
    db.add(AppSetting(key=COPIES_NOTED_KEY, value=True))
    await db.commit()


async def _held_by_a_copy(db: AsyncSession, assets: Sequence[Any]) -> set[uuid.UUID]:
    """Which of these files have the same content as a file that stays on this computer.

    A copy of a private file is private. The same content means the same size and SHA-256, or
    the same size and quick hash while one of the two has no SHA-256 yet: a doubt means private.
    A file the owner released by name is not held, but its release does not reach its copies.
    Empty files do not count. Nothing of the files is opened.
    """
    asked = [a for a in assets if a.size_bytes and (a.fast_hash or a.sha256)]
    if not asked:
        return set()
    released = await _released_ids(db, [a.id for a in asked])
    asked = [a for a in asked if a.id not in released]
    held: set[uuid.UUID] = set()
    for start in range(0, len(asked), _ASKED_AT_ONCE):
        held |= await _held_among(db, asked[start : start + _ASKED_AT_ONCE])
    return held


async def _released_ids(db: AsyncSession, asset_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    from app.db.models import AuditLog

    of = AuditLog.details["asset_id"].astext
    query = select(of).where(
        AuditLog.action_type == RELEASED,
        AuditLog.reverted_at.is_(None),
        of.in_([str(i) for i in asset_ids]),
    )
    return {uuid.UUID(found) for found in await db.scalars(query)}


def _same_content(asset: Any, other: Any) -> bool:
    if other.id == asset.id or other.size_bytes != asset.size_bytes:
        return False
    if asset.sha256 and other.sha256:
        return asset.sha256 == other.sha256
    return bool(asset.fast_hash) and asset.fast_hash == other.fast_hash


async def _held_among(db: AsyncSession, asked: Sequence[Any]) -> set[uuid.UUID]:

    tests = _content_tests(asked)
    query = select(*_record_columns()).where(or_(*tests))
    others = [o for o in (await db.execute(query)).all() if any(_same_content(a, o) for a in asked)]
    if not others:
        return set()
    kept = await private_by_record(db, others)
    kept |= await _released_ids(db, [o.id for o in others])  # a release does not reach copies
    return {a.id for a in asked if any(o.id in kept and _same_content(a, o) for o in others)}


async def private_by_record(db: AsyncSession, rows: Sequence[Any]) -> set[uuid.UUID]:
    """Which of these files are private for what is known of them in the database: their folder,
    the place they lie in, their words, a private category or the vault. Not for being a copy.

    The rows carry id, root_id, full_path, filename, extracted_text_preview and private_found.
    """
    from app.db.models import WatchedRoot
    from app.services.runtime_settings import get_runtime_value

    ids = [row.id for row in rows]
    open_roots = set(
        await db.scalars(
            select(WatchedRoot.id).where(
                WatchedRoot.local_only.is_(False), WatchedRoot.is_intake.is_(False)
            )
        )
    )
    known = await _of_the_vault(db, rows)
    if await get_runtime_value(db, "private_categories_stay_local"):
        known |= await in_private_categories(db, ids)
    folders = await private_folders(db)

    def _reads_as_private() -> set[uuid.UUID]:
        return {
            o.id
            for o in rows
            if o.id in known
            or o.root_id not in open_roots
            or o.private_found
            or lies_in(o.full_path, folders)
            or detect_sensitivity(o.full_path, o.filename, o.extracted_text_preview or "", False)
        }

    return await asyncio.to_thread(_reads_as_private)


async def every_private_file(db: AsyncSession) -> set[uuid.UUID]:
    """Every file on record that stays on this computer today, for any reason."""
    query = select(*_record_columns()).order_by(Asset.id)
    found: set[uuid.UUID] = set()
    last: uuid.UUID | None = None
    while True:
        batch = query if last is None else query.where(Asset.id > last)
        rows = (await db.execute(batch.limit(_ASKED_AT_ONCE))).all()
        if not rows:
            return found
        found |= await private_by_record(db, rows)
        found |= await _held_by_a_copy(db, rows)
        last = rows[-1].id


async def in_private_folder(db: AsyncSession, asset: Any) -> bool:
    """True if the file stays here: for where it is, for the vault, or as a copy of a private one.

    Every way out asks this.
    """
    return await in_private_place(db, asset) or bool(await held_here(db, [asset]))


async def in_private_place(db: AsyncSession, asset: Any) -> bool:
    """True if the file's own watched folder is private, or any private folder holds it.

    A file's record belongs to one folder, and a private folder may lie inside an open one, or
    a file may have been moved into one. So the folder of the record alone never answers this.
    A record whose folder cannot be found counts as private.
    """
    from app.db.models import WatchedRoot

    root = await db.get(WatchedRoot, asset.root_id) if asset.root_id else None
    if root is None or root.local_only:
        return True
    return lies_in(asset.full_path, await private_folders(db))


async def keep_private_after_move(
    db: AsyncSession, asset: Any, old_path: str, new_path: str
) -> None:
    """A file that leaves a private folder goes on being private, wherever it is now.

    Its record is given to the private folder it leaves, the deepest one if several hold it.
    Called wherever a file's path changes. Does not commit.
    """
    from app.db.models import WatchedRoot

    query = select(WatchedRoot).where(WatchedRoot.local_only.is_(True))
    private = list(await db.scalars(query))
    if not private or asset.root_id in {root.id for root in private}:
        return
    if lies_in(new_path, folder_forms(root.root_path for root in private)):
        return
    holding = [r for r in private if lies_in(old_path, folder_forms([r.root_path]))]
    if holding:
        asset.root_id = max(holding, key=lambda r: len(Path(r.root_path).parts)).id


async def any_must_stay(db: AsyncSession, asset_ids: Iterable[uuid.UUID]) -> bool:
    """Asked again just before anything about these files leaves, from the database alone.

    True if one lies in a private folder, is linked to a private category, or has no record.
    """
    from app.db.models import WatchedRoot

    wanted = set(asset_ids)
    if not wanted:
        return False
    assets = list(await db.scalars(select(Asset).where(Asset.id.in_(wanted))))
    if len(assets) != len(wanted):
        return True
    private = set(await db.scalars(select(WatchedRoot.id).where(WatchedRoot.local_only.is_(True))))
    folders = await private_folders(db)
    for asset in assets:
        if asset.root_id in private or lies_in(asset.full_path, folders):
            return True
        if await linked_to_private_category(db, asset.id):
            return True
    return bool(await held_here(db, assets))


def _path_under(column: Any, folder: Path) -> Any:
    """The same test as `lies_in`, made by the database. Windows takes no notice of case."""
    tests = []
    for form in {_plain_form(str(folder)), _plain_form(os.path.realpath(folder))}:
        prefix = form.rstrip(os.sep) + os.sep
        if os.name == "nt":
            tests.append(func.lower(column).startswith(prefix.lower(), autoescape=True))
        else:
            tests.append(column.startswith(prefix, autoescape=True))
    return or_(*tests)


async def revoke_asset_cloud_sends(db: AsyncSession, asset_id: uuid.UUID) -> None:
    """No send of this file that waits or was approved goes ahead. Does not commit."""
    from datetime import UTC, datetime

    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus

    await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
            ActionProposal.status.in_([ProposalStatus.PROPOSED, ProposalStatus.APPROVED]),
            ActionProposal.asset_id == asset_id,
        )
        .values(status=ProposalStatus.REJECTED, decided_at=datetime.now(UTC))
    )


async def revoke_cloud_sends(db: AsyncSession, root_id: uuid.UUID) -> None:
    """A folder became private: no send of its files that waits or was approved goes ahead.

    They are kept local, also if the folder later allows cloud AI again. Does not commit.
    """
    from datetime import UTC, datetime

    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus, WatchedRoot

    root = await db.get(WatchedRoot, root_id)
    theirs = [Asset.root_id == root_id]
    if root is not None:  # also the files inside it that another folder's record holds
        theirs.append(_path_under(Asset.full_path, Path(root.root_path)))
    await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
            ActionProposal.status.in_([ProposalStatus.PROPOSED, ProposalStatus.APPROVED]),
            ActionProposal.asset_id.in_(select(Asset.id).where(or_(*theirs))),
        )
        .values(status=ProposalStatus.REJECTED, decided_at=datetime.now(UTC))
    )


async def revoke_file_sends(db: AsyncSession, asset_id: uuid.UUID) -> None:
    """No send of this one file that waits or was approved goes ahead. Does not commit."""
    from datetime import UTC, datetime

    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus

    await db.execute(
        update(ActionProposal)
        .where(
            ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
            ActionProposal.status.in_([ProposalStatus.PROPOSED, ProposalStatus.APPROVED]),
            ActionProposal.asset_id == asset_id,
        )
        .values(status=ProposalStatus.REJECTED, decided_at=datetime.now(UTC))
    )


def under_folders(column: Any, folders: Iterable[str]) -> list[Any]:
    """Database tests for "the path lies in one of these folders"."""
    return [_path_under(column, Path(folder)) for folder in folders]


def read_if_same(full_path: str, sha256: str) -> tuple[bytes | None, bool]:
    """(the file's bytes if they have this hash, whether a readable file differs from it).

    The file is read once, so the bytes handed back are the bytes that were hashed.
    """
    from app.services.hashing import openable_path

    try:
        data = openable_path(full_path).read_bytes()
    except OSError:
        return None, False
    if hashlib.sha256(data).hexdigest() != sha256:
        return None, True
    return data, False


async def checked_picture(db: AsyncSession, asset: Asset) -> tuple[bytes | None, bool]:
    """(the picture's bytes if the cloud may have them, whether it should be read again).

    A picture with readable text goes only as it was when that text was read and checked; one
    with none goes only as it was when the owner approved it.
    """
    from app.config import settings
    from app.db.models import ActionProposal, ProposalActionType, ProposalStatus

    text = asset.extracted_text_preview or ""
    if needs_cloud_consent(asset.ext, text, settings.cloud_consent_min_text_chars):
        approval = await db.scalar(
            select(ActionProposal)
            .where(
                ActionProposal.asset_id == asset.id,
                ActionProposal.action_type == ProposalActionType.CLOUD_SEND,
                ActionProposal.status == ProposalStatus.APPROVED,
            )
            .order_by(ActionProposal.decided_at.desc())
            .limit(1)
        )
        expected = approval.payload.get("file_sha256") if approval else None
    else:
        expected = asset.text_sha256
    if not expected:
        return None, True
    data, changed = await asyncio.to_thread(read_if_same, asset.full_path, expected)
    if data is not None and is_not_a_picture(data):  # a program or a ZIP under a picture's name
        return None, False
    return data, changed


async def picture_text_cut(db: AsyncSession, asset: Asset) -> bool:
    """Whether a picture's text may be longer than what was stored, so it cannot all be checked."""
    from app.db.models import AssetChunk
    from app.services.extractors import CHECKED_CHUNKS, IMAGE_EXTENSIONS

    if (asset.ext or "").lower() not in IMAGE_EXTENSIONS:
        return False
    stored = await db.scalar(
        select(func.count()).select_from(AssetChunk).where(AssetChunk.asset_id == asset.id)
    )
    return (stored or 0) >= CHECKED_CHUNKS


async def read_again(db: AsyncSession, asset_id: uuid.UUID) -> None:
    """Hand a file back to the reader: what is stored is not known to be what is on disk."""
    from app.db.models import AssetStatus

    await db.execute(
        update(Asset)
        .where(
            Asset.id == asset_id,
            Asset.status.in_([AssetStatus.INDEXED, AssetStatus.INBOX, AssetStatus.LINKED]),
        )
        .values(status=AssetStatus.NEW)
    )
    await db.commit()


async def in_private_categories(db: AsyncSession, asset_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Which of these files are linked to a private category, however deep it lies."""
    from app.db.models import AssetLink, LinkTargetType

    private = await private_category_ids(db)
    wanted = set(asset_ids)
    if not private or not wanted:
        return set()
    stmt = select(AssetLink.asset_id).where(
        AssetLink.asset_id.in_(wanted),
        AssetLink.target_type == LinkTargetType.CATEGORY,
        AssetLink.target_id.in_(private),
    )
    return set(await db.scalars(stmt))


async def linked_to_private_category(db: AsyncSession, asset_id: uuid.UUID) -> bool:
    """True if the asset is linked to a private category and the setting is on."""
    from app.services.runtime_settings import get_runtime_value

    if not await get_runtime_value(db, "private_categories_stay_local"):
        return False
    return bool(await in_private_categories(db, [asset_id]))


def is_private_content(
    local_only: bool,
    text: str,
    category_sensitive: bool = False,
    private_categories_stay_local: bool = True,
) -> bool:
    """Single rule for whether a file must stay on this computer."""
    if local_only:
        return True
    if is_text_sensitive(text):
        return True
    return bool(category_sensitive and private_categories_stay_local)


def detect_sensitivity(full_path: str, filename: str, preview: str, root_local_only: bool) -> bool:
    """Pure privacy gate: flags sensitive personal/financial/identity content for local-only handling."""
    names = (filename, full_path)  # an upload sends the folders' names too
    if any(SECRET_FILE_NAMES.search(name) for name in names):
        return True
    if any(_PASSPORT_IN_NAME.search(_written_plainly(name)) for name in names):
        return True
    return is_private_content(root_local_only, f"{full_path}\n{filename}\n{preview}")


# Whether a file's own path, name and preview read as private, per (file, change time). A file
# that changes gets a new time, so it is read again. Every write that changes a path or a preview
# moves the time (only hashes and scan marks keep it: app/db/change_time.py).
_READS_PRIVATE: OrderedDict[tuple[uuid.UUID, datetime], bool] = OrderedDict()
READS_PRIVATE_KEPT = 100_000
_READ_AT_ONCE = 500


def _read_files(rows: Sequence[Any]) -> list[tuple[tuple[uuid.UUID, datetime], bool]]:
    """Which of these files read as private; stops at the first that does. Runs in a thread."""
    found = []
    for asset_id, changed, full_path, filename, preview in rows:
        hit = detect_sensitivity(full_path, filename, preview or "", False)
        found.append(((asset_id, changed), hit))
        if hit:
            break
    return found


async def _any_reads_private(db: AsyncSession, files: list[tuple[uuid.UUID, datetime]]) -> bool:
    unseen = []
    for key in files:
        known = _READS_PRIVATE.get(key)
        if known is None:
            unseen.append(key[0])
            continue
        _READS_PRIVATE.move_to_end(key)
        if known:
            return True
    for start in range(0, len(unseen), _READ_AT_ONCE):
        rows = await db.execute(
            select(
                Asset.id,
                Asset.updated_at,
                Asset.full_path,
                Asset.filename,
                Asset.extracted_text_preview,
            ).where(Asset.id.in_(unseen[start : start + _READ_AT_ONCE]))
        )
        found = await asyncio.to_thread(_read_files, rows.all())
        _READS_PRIVATE.update(found)
        while len(_READS_PRIVATE) > READS_PRIVATE_KEPT:
            _READS_PRIVATE.popitem(last=False)
        if found and found[-1][1]:
            return True
    return False


TRANSCRIPTS_CHECKED_KEY = "transcripts_checked"


async def check_stored_transcripts(db: AsyncSession) -> int:
    """Transcripts already kept are checked once for each version of the check. Commits.

    A mark of its own holds the version. A recording with as many passages as are kept may go
    on past them, so it cannot be checked and stays here. Nothing here makes a file less private.
    """
    from app.db.models import AssetChunk
    from app.db.models_system import AppSetting
    from app.services.extractors import EARLIER_STORED_CHUNKS, STORED_CHUNKS
    from app.services.read_result import READER_VERSION
    from app.services.transcription import SOURCE_WHISPER

    mark = await db.get(AppSetting, TRANSCRIPTS_CHECKED_KEY)
    if mark is not None and mark.value == READER_VERSION:
        return 0
    looked_at, after = 0, uuid.UUID(int=0)
    while True:
        kept = select(Asset).where(Asset.text_source == SOURCE_WHISPER, Asset.id > after)
        assets = list(await db.scalars(kept.order_by(Asset.id).limit(_READ_AT_ONCE)))
        if not assets:
            break
        after = assets[-1].id
        for asset in assets:
            if asset.private_found:
                continue
            stmt = select(AssetChunk.content).where(AssetChunk.asset_id == asset.id)
            chunks = list(await db.scalars(stmt.order_by(AssetChunk.chunk_index)))
            text = "\n".join([asset.extracted_text_preview or "", *chunks])
            cut = len(chunks) == EARLIER_STORED_CHUNKS or len(chunks) >= STORED_CHUNKS
            if cut or is_text_sensitive(text):
                asset.private_found = True
        looked_at += len(assets)
        await db.commit()
    if mark is None:
        db.add(AppSetting(key=TRANSCRIPTS_CHECKED_KEY, value=READER_VERSION))
    else:
        mark.value = READER_VERSION
    await db.commit()
    return looked_at


async def private_category_ids(db: AsyncSession) -> set[uuid.UUID]:
    """Every private category: it, or any one above it, is marked sensitive or reads like it."""
    from app.db.models import Category

    categories = {c.id: c for c in (await db.scalars(select(Category))).all()}

    def private(category_id: uuid.UUID | None) -> bool:
        seen: set[uuid.UUID] = set()
        while category_id in categories and category_id not in seen:
            seen.add(category_id)
            category = categories[category_id]
            if category.is_sensitive or is_name_sensitive(
                f"{category.name}\n{category.description or ''}"
            ):
                return True
            category_id = category.parent_id
        return False

    return {c for c in categories if private(c)}


def _in_any(folders: list[tuple[uuid.UUID, str]], roots: list[Path]) -> set[uuid.UUID]:
    return {key for key, folder in folders if any(is_inside(Path(folder), root) for root in roots)}


async def private_targets(db: AsyncSession) -> set[uuid.UUID]:
    """Ids of the projects and categories whose names stay on this computer. Read fresh each time.

    A category is private when it, or one above it, is marked sensitive or reads like it. A
    project is private when its own words or folder do, or when any file linked to it is in a
    local-only folder, reads as private, or is linked to a private category.
    """
    from app.db.models import AssetLink, LinkTargetType, Project

    private_categories = await private_category_ids(db)
    private = set(private_categories)

    local_roots = [
        Path(path)
        for path in await db.scalars(
            select(WatchedRoot.root_path).where(WatchedRoot.local_only.is_(True))
        )
    ]
    folders: list[tuple[uuid.UUID, str]] = []
    for project in (await db.scalars(select(Project))).all():
        folder = project.canonical_folder
        words = [project.name, project.description, folder, *(project.keywords or [])]
        if is_name_sensitive("\n".join(str(w) for w in words if w)):
            private.add(project.id)
        elif folder:
            folders.append((project.id, folder))
    # Comparing folders asks the disk, and a drive that is away is slow to answer.
    private.update(await asyncio.to_thread(_in_any, folders, local_roots))

    # What the database can answer alone, before any file is read.
    category_link = aliased(AssetLink)
    private.update(
        await db.scalars(
            select(AssetLink.target_id)
            .join(Asset, Asset.id == AssetLink.asset_id)
            .join(WatchedRoot, WatchedRoot.id == Asset.root_id)
            .where(
                AssetLink.target_type == LinkTargetType.PROJECT,
                or_(
                    WatchedRoot.local_only.is_(True),
                    *(_path_under(Asset.full_path, root) for root in local_roots),
                    Asset.private_found.is_(True),
                    Asset.id.in_(
                        select(category_link.asset_id).where(
                            category_link.target_type == LinkTargetType.CATEGORY,
                            category_link.target_id.in_(private_categories),
                        )
                    ),
                ),
            )
            .distinct()
        )
    )

    rest: dict[uuid.UUID, list[tuple[uuid.UUID, datetime]]] = {}
    for project_id, asset_id, changed in await db.execute(
        select(AssetLink.target_id, Asset.id, Asset.updated_at)
        .join(Asset, Asset.id == AssetLink.asset_id)
        .where(
            AssetLink.target_type == LinkTargetType.PROJECT,
            AssetLink.target_id.not_in(private),
        )
    ):
        rest.setdefault(project_id, []).append((asset_id, changed))
    for project_id, files in rest.items():
        if await _any_reads_private(db, files):
            private.add(project_id)
    return private
