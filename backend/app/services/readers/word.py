"""Word files: body, tables, text boxes, headers, footers, notes and comments."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from app.services.readers.items import Item, Limits, Part
from app.services.readers.package import Package, Rule, common_rule, main_part, read_all

_TEXT = frozenset({"t", "delText", "instrText", "delInstrText"})
# Content control names and tags, bookmark names, form defaults and drop-down entries.
_VALUES = frozenset(
    {"alias", "tag", "bookmarkStart", "name", "default", "helpText", "statusText"}
    | {"listItem", "listEntry"}
)
_PARTS = {
    "header": Part.HEADER,
    "footer": Part.FOOTER,
    "comments": Part.COMMENT,
    "footnotes": Part.NOTE,
    "endnotes": Part.NOTE,
}


def read(path: Path, limits: Limits) -> Iterator[Item]:
    with Package(path, limits) as package:
        main = main_part(package, "document", "body")

        def rule_for(name: str, kind: str, content_type: str) -> Rule:
            if name == main:
                return Rule("text", Part.BODY, _TEXT, keep=True, values=_VALUES)
            if kind in _PARTS:
                return Rule("text", _PARTS[kind], _TEXT, keep=True, values=_VALUES)
            if kind == "glossaryDocument":
                return Rule("text", Part.METADATA, _TEXT, values=_VALUES)
            return common_rule(name, kind, content_type)

        yield from read_all(package, rule_for, numbers={})
