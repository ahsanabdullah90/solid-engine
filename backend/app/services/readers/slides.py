"""PowerPoint files: slides in their order, speaker notes, comments and the slide masters."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from app.services.readers.items import Item, Limits, Part
from app.services.readers.package import Package, Rule, common_rule, main_part, read_all

_TEXT = frozenset({"t", "text"})
_TEMPLATES = frozenset({"slideMaster", "slideLayout", "notesMaster", "handoutMaster"})


def _slide_numbers(package: Package, main: str) -> dict[str, int]:
    """The number of each slide, and of the notes and comments that belong to it."""
    targets = {link.rel_id: link.target for link in package.links.get(main, [])}
    numbers: dict[str, int] = {}
    number = 0
    for element, attributes in package.elements(main):
        # `id` is the slide's own number; the relationship is the attribute with "rId".
        if element == "sldId":
            number += 1
            for value in attributes.values():
                if value in targets:
                    numbers[targets[value]] = number
    for slide, slide_number in list(numbers.items()):
        for link in package.links.get(slide, []):
            if link.kind in ("notesSlide", "comments"):
                numbers[link.target] = slide_number
    return numbers


def read(path: Path, limits: Limits) -> Iterator[Item]:
    with Package(path, limits) as package:
        main = main_part(package, "presentation", "sldIdLst")

        def rule_for(name: str, kind: str, content_type: str) -> Rule:
            if kind == "slide":
                return Rule("text", Part.SLIDE, _TEXT, keep=True)
            if kind == "notesSlide":
                return Rule("text", Part.NOTE, _TEXT, keep=True)
            if kind == "comments":
                return Rule("text", Part.COMMENT, _TEXT, keep=True)
            if kind in _TEMPLATES:
                return Rule("text", Part.METADATA, _TEXT)
            if name == main:
                return Rule("data")
            return common_rule(name, kind, content_type)

        # The main part is data only: its element ids are not the writer's words.
        yield from read_all(package, rule_for, _slide_numbers(package, main))
