"""Email files (.eml): who, when, what about, the text, and the names of attachments."""

from __future__ import annotations

from collections.abc import Iterator
from email import errors, policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import cast

from app.services.readers import web
from app.services.readers.items import Item, Limits, Part, Reason, Segment, Skipped, TooLarge

_SHOWN = ("Subject", "From", "To", "Cc", "Date")
_MAX_DEPTH = 20
_BROKEN = (
    errors.StartBoundaryNotFoundDefect,
    errors.CloseBoundaryNotFoundDefect,
    errors.MultipartInvariantViolationDefect,
    errors.InvalidBase64CharactersDefect,
    errors.InvalidBase64PaddingDefect,
    errors.InvalidBase64LengthDefect,
)
_ENCRYPTED = frozenset(
    {"application/pkcs7-mime", "application/x-pkcs7-mime", "application/pgp-encrypted"}
)


def _headers(message: EmailMessage) -> Iterator[Item]:
    shown = [f"{name}: {message[name]}" for name in _SHOWN if message[name]]
    if shown:
        yield Segment(Part.METADATA, "\n".join(shown))
    lower = {name.lower() for name in _SHOWN}
    other = [f"{key}: {value}" for key, value in message.items() if key.lower() not in lower]
    if other:
        yield Segment(Part.METADATA, "\n".join(other), keep=False)


def _walk(message: EmailMessage, *, keep_html: bool, depth: int) -> Iterator[Item]:
    if depth > _MAX_DEPTH:
        yield Skipped(Part.ATTACHMENT, Reason.TOO_LARGE)
        return
    kind = message.get_content_type()
    name = message.get_filename()
    if name:
        yield Segment(Part.ATTACHMENT, name)
    if message.is_multipart():
        if kind == "message/rfc822":
            for inner in cast(list[EmailMessage], message.get_payload()):
                yield from _headers(inner)
                yield from _walk(inner, keep_html=_plain_missing(inner), depth=depth + 1)
        else:
            for extra in (message.preamble, message.epilogue):
                if extra and extra.strip():
                    yield Segment(Part.METADATA, extra, keep=False)
            for inner in cast(list[EmailMessage], message.get_payload()):
                yield from _walk(inner, keep_html=keep_html, depth=depth + 1)
    elif message.get_content_maintype() == "multipart":
        yield Skipped(Part.BODY, Reason.DAMAGED)
    elif kind in _ENCRYPTED:
        yield Skipped(Part.BODY, Reason.PASSWORD)
    elif message.get_content_maintype() == "text":
        data = cast(bytes, message.get_payload(decode=True) or b"")
        text, sound = web.decode(data, message.get_content_charset())
        if not sound:
            yield Skipped(Part.BODY, Reason.DAMAGED)
        attached = message.get_content_disposition() == "attachment"
        if kind == "text/html":
            yield from web.read_html(text, keep=keep_html and not attached)
        else:
            yield Segment(Part.BODY, text, keep=not attached)
    elif message.get_content_maintype() == "image":
        yield Skipped(Part.PICTURE, Reason.PICTURE)
    else:
        yield Skipped(Part.ATTACHMENT, Reason.ATTACHMENT)
    # Looked at last: some faults are only found while the content is decoded.
    if any(isinstance(defect, _BROKEN) for defect in message.defects):
        yield Skipped(Part.BODY, Reason.DAMAGED)


def _plain_missing(message: EmailMessage) -> bool:
    """The HTML version is shown only when there is no plain one."""
    return not any(
        part.get_content_type() == "text/plain" and part.get_content_disposition() != "attachment"
        for part in message.walk()
    )


def read(path: Path, limits: Limits) -> Iterator[Item]:
    if path.stat().st_size > limits.file_bytes:
        raise TooLarge
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    if not message.keys():
        yield Skipped(Part.BODY, Reason.DAMAGED)
    yield from _headers(message)
    yield from _walk(message, keep_html=_plain_missing(message), depth=0)
