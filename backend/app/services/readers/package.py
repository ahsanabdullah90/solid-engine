"""Office files (docx, xlsx, pptx): the zip, its parts and what points at what.

Nothing is unpacked to disk. Parts are found by the package's own relationships, and every
part in the zip is accounted for: read, or reported as skipped.
"""

from __future__ import annotations

import posixpath
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import unquote
from xml.parsers import expat

from app.services.readers.items import (
    Damaged,
    Item,
    Limits,
    Locked,
    Part,
    Reason,
    Segment,
    Skipped,
    TooLarge,
    WrongKind,
)

# A password-protected Office file is not a zip but an old-style compound file.
_COMPOUND_FILE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_READ_SIZE = 64 * 1024
_BLOCK = 8_000

# Attributes that hold words: the first are shown to a reader, the others only checked.
_SHOWN_ATTRIBUTES = frozenset({"descr", "title"})
_HIDDEN_ATTRIBUTES = frozenset({"author", "display", "displayText", "instr", "tooltip"})
# Elements after which a line or a cell ends.
_BREAKS = {"p": "\n", "br": "\n", "cr": "\n", "tab": "\t", "noBreakHyphen": "-"}


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def walk_xml(
    stream: IO[bytes],
    start: Callable[[str, dict[str, str]], None],
    end: Callable[[str], None],
    text: Callable[[str], None],
) -> Iterator[None]:
    """Parse XML a block at a time, yielding after each block.

    A document type declaration is refused in every encoding, so no entity is ever expanded.
    """
    parser = expat.ParserCreate(namespace_separator="}")

    def refuse(*_args: object) -> None:
        raise Damaged("XML with a document type declaration")

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.buffer_text = True

    def begin(name: str, attributes: dict[str, str]) -> None:
        plain: dict[str, str] = {}
        for key, value in attributes.items():
            # Two attributes can share a short name, such as `id` and `r:id`: keep both.
            short = _local(key)
            plain[key if short in plain else short] = value
        start(_local(name), plain)

    parser.StartElementHandler = begin
    parser.EndElementHandler = lambda name: end(_local(name))
    parser.CharacterDataHandler = text
    while chunk := stream.read(_READ_SIZE):
        parser.Parse(chunk, False)
        yield
    parser.Parse(b"", True)
    yield


@dataclass(frozen=True)
class Link:
    rel_id: str
    kind: str  # the last word of the relationship type, such as "header"
    target: str  # a part name, or an address when external
    external: bool


class Package:
    def __init__(self, path: Path, limits: Limits) -> None:
        with path.open("rb") as handle:
            if handle.read(len(_COMPOUND_FILE)) == _COMPOUND_FILE:
                raise Locked
        self.limits = limits
        self.zip = zipfile.ZipFile(path)
        try:
            self._open_parts()
        except BaseException:
            # An open handle would stop Windows from moving the file.
            self.zip.close()
            raise

    def _open_parts(self) -> None:
        limits = self.limits
        entries = [entry for entry in self.zip.infolist() if not entry.is_dir()]
        if len(entries) > limits.parts:
            raise TooLarge
        if sum(entry.file_size for entry in entries) > limits.unpacked_bytes:
            raise TooLarge
        if any(entry.flag_bits & 0x1 for entry in entries):
            raise Locked
        # Part names do not differ by upper and lower case in an Office file.
        self.entries = {entry.filename.lower(): entry for entry in entries}
        if len(self.entries) != len(entries):
            raise Damaged("two parts with one name")
        self.defaults: dict[str, str] = {}
        self.overrides: dict[str, str] = {}
        self._read_content_types()
        self.links: dict[str, list[Link]] = {}
        self.link_files: set[str] = set()
        for name in self.entries:
            folder, base = posixpath.split(name)
            if posixpath.basename(folder) == "_rels" and base.endswith(".rels"):
                source = posixpath.join(posixpath.dirname(folder), base[: -len(".rels")])
                self.links[source] = list(self._read_links(name, source))
                self.link_files.add(name)

    def __enter__(self) -> Package:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.zip.close()

    def open(self, name: str) -> IO[bytes]:
        entry = self.entries[name]
        if entry.file_size > self.limits.part_bytes:
            raise TooLarge
        return self.zip.open(entry)

    def elements(self, name: str) -> Iterator[tuple[str, dict[str, str]]]:
        """The start of every element of a small bookkeeping part."""
        found: list[tuple[str, dict[str, str]]] = []
        with self.open(name) as stream:
            for _ in walk_xml(
                stream, lambda n, a: found.append((n, a)), lambda n: None, lambda t: None
            ):
                yield from found
                found.clear()

    def _read_content_types(self) -> None:
        if "[content_types].xml" not in self.entries:
            raise Damaged("no list of content types")
        for element, attributes in self.elements("[content_types].xml"):
            if element == "Default":
                self.defaults[attributes.get("Extension", "").lower()] = attributes.get(
                    "ContentType", ""
                )
            elif element == "Override":
                name = attributes.get("PartName", "").lstrip("/").lower()
                self.overrides[unquote(name)] = attributes.get("ContentType", "")

    def _read_links(self, rels: str, source: str) -> Iterator[Link]:
        for element, attributes in self.elements(rels):
            if element != "Relationship":
                continue
            target = attributes.get("Target", "")
            external = attributes.get("TargetMode") == "External"
            if not external:
                target = unquote(target)
                if not target.startswith("/"):
                    target = posixpath.join(posixpath.dirname(source), target)
                target = posixpath.normpath(target).lstrip("/").lower()
            kind = attributes.get("Type", "").rstrip("/").rsplit("/", 1)[-1]
            yield Link(attributes.get("Id", ""), kind, target, external)

    def content_type(self, name: str) -> str:
        return self.overrides.get(name) or self.defaults.get(name.rsplit(".", 1)[-1], "")

    def kinds(self) -> dict[str, str]:
        """For each part, what the first relationship pointing at it calls it."""
        kinds: dict[str, str] = {}
        for links in self.links.values():
            for link in links:
                if not link.external:
                    kinds.setdefault(link.target, link.kind)
        return kinds


@dataclass(frozen=True)
class Rule:
    """What to do with a part."""

    action: str  # "text", "data", "ignore", "skip", "unknown", or a reader's own word
    part: Part = Part.METADATA
    elements: frozenset[str] = frozenset()  # the elements whose text counts
    keep: bool = False
    reason: Reason | None = None
    values: frozenset[str] = frozenset()  # elements whose every attribute is checked


IGNORE = Rule("ignore")
DATA = Rule("data")
UNKNOWN = Rule("unknown")
_DRAWING = Rule("text", Part.BODY, frozenset({"t"}), keep=True)
_CHART = Rule("text", Part.BODY, frozenset({"t", "v", "f"}))

# Layout and bookkeeping: none of the writer's words.
_LAYOUT = frozenset(
    "styles stylesWithEffects theme themeOverride fontTable font numbering webSettings calcChain "
    "printerSettings presProps viewProps tableStyles chartStyle chartColorStyle diagramLayout "
    "diagramQuickStyle diagramColors customXmlProps sheetMetadata volatileDependencies "
    "commentsExtended commentsIds commentsExtensible revisionInfo vbaData origin".split()
)
# Words and values kept as data: all of it is checked, none of it is shown.
_DATA = frozenset(
    "core-properties extended-properties custom-properties customXml people person externalLink "
    "connections queryTable pivotTable pivotCacheDefinition pivotCacheRecords slicer slicerCache "
    "timeline timelineCacheDefinition revisionHeaders revisionLog usernames table ctrlProp "
    "classificationlabels webextension taskpanes webextensiontaskpanes signature tags "
    "commentAuthors authors changesInfo settings mailMergeSource recipientData".split()
)
_MACROS = frozenset("vbaProject attachedToolbars xlMacrosheet xlIntlMacrosheet".split())
_ATTACHMENTS = frozenset("oleObject package audio video media control".split())
_PICTURE_EXTENSIONS = frozenset("png jpg jpeg gif bmp tif tiff emf wmf svg webp wdp".split())


def common_rule(name: str, kind: str, content_type: str) -> Rule:
    """The rule for parts that any kind of Office file can have."""
    if kind in _MACROS or "vbaProject" in content_type or "macrosheet" in content_type:
        return Rule("skip", Part.MACRO, reason=Reason.MACROS)
    if (
        kind in ("image", "thumbnail", "hdphoto")
        or content_type.startswith("image/")
        or name.rsplit(".", 1)[-1] in _PICTURE_EXTENSIONS
    ):
        return Rule("skip", Part.PICTURE, reason=Reason.PICTURE)
    if kind in _ATTACHMENTS or content_type.startswith(("audio/", "video/")):
        return Rule("skip", Part.ATTACHMENT, reason=Reason.ATTACHMENT)
    if kind in _LAYOUT:
        return IGNORE
    if kind in _DATA:
        return DATA
    if kind == "vmlDrawing":
        # Old-style drawings are often not proper XML.
        return Rule("vml")
    if kind in ("drawing", "diagramData", "diagramDrawing", "chartUserShapes"):
        return _DRAWING
    if kind in ("chart", "chartEx"):
        return _CHART
    return UNKNOWN


def read_text_part(
    package: Package, name: str, rule: Rule, number: int | None = None
) -> Iterator[Item]:
    """The words of one XML part. With no `elements`, every text and value counts."""
    everything = not rule.elements
    body: list[str] = []
    shown: list[str] = []
    hidden: list[str] = []
    depth = 0
    size = 0
    started = False

    def start(element: str, attributes: dict[str, str]) -> None:
        nonlocal depth, size
        if element in rule.elements:
            depth += 1
        for key, value in attributes.items():
            if not value:
                continue
            if everything or element in rule.values:
                hidden.append(value)
            elif key in _SHOWN_ATTRIBUTES:
                shown.append(value)
            elif key in _HIDDEN_ATTRIBUTES:
                hidden.append(value)

    def end(element: str) -> None:
        nonlocal depth
        if element in rule.elements:
            depth -= 1
        if everything:
            body.append("\n")
        elif element in _BREAKS:
            body.append(_BREAKS[element])

    def text(data: str) -> None:
        nonlocal size
        if everything or depth:
            body.append(data)
            size += len(data)

    def block() -> Iterator[Item]:
        nonlocal size, started
        joined = "".join(body)
        body.clear()
        size = 0
        if joined.strip():
            yield Segment(rule.part, joined, number, keep=rule.keep, continues=started)
            started = True

    with package.open(name) as stream:
        for _ in walk_xml(stream, start, end, text):
            if size >= _BLOCK:
                yield from block()
    yield from block()
    for words, keep in ((shown, rule.keep), (hidden, False)):
        if words:
            yield Segment(rule.part, "\n".join(words), number, keep=keep)


PART_ERRORS = (Damaged, expat.ExpatError, zipfile.BadZipFile, ValueError, NotImplementedError)


def read_part(package: Package, name: str, rule: Rule, number: int | None = None) -> Iterator[Item]:
    """Apply a rule to one part. A part that cannot be read is skipped, not the whole file."""
    if rule.action == "ignore":
        return
    if rule.action == "skip":
        assert rule.reason is not None
        yield Skipped(rule.part, rule.reason, number)
        return
    if rule.action == "unknown":
        # Check what can be seen in it, and say that it was not properly read.
        yield Skipped(rule.part, Reason.NO_READER, number)
    try:
        if rule.action == "text":
            yield from read_text_part(package, name, rule, number)
        else:
            yield from read_text_part(package, name, DATA, number)
    except TooLarge:
        yield Skipped(rule.part, Reason.TOO_LARGE, number)
    except PART_ERRORS:
        if rule.action == "vml":
            with package.open(name) as stream:
                raw = stream.read().decode("utf-8", errors="replace")
            yield Segment(rule.part, raw, number, keep=False)
        elif rule.action != "unknown":
            yield Skipped(rule.part, Reason.DAMAGED, number)


_ORDER = {Part.BODY: 0, Part.SHEET: 0, Part.SLIDE: 0, Part.NOTE: 1, Part.COMMENT: 2}


def read_all(
    package: Package,
    rule_for: Callable[[str, str, str], Rule],
    numbers: Mapping[str, int],
    special: Mapping[str, Callable[[str, int | None], Iterator[Item]]] | None = None,
) -> Iterator[Item]:
    """Every part of the package, the main text first, then the addresses it points at."""
    kinds = package.kinds()
    planned = []
    for name in package.entries:
        if name == "[content_types].xml" or name in package.link_files:
            continue
        rule = rule_for(name, kinds.get(name, ""), package.content_type(name))
        planned.append((_ORDER.get(rule.part, 3), numbers.get(name, 0), name, rule))
    for _, _, name, rule in sorted(planned, key=lambda plan: plan[:3]):
        number = numbers.get(name)
        if special and rule.action in special:
            yield from special[rule.action](name, number)
        else:
            yield from read_part(package, name, rule, number)
    addresses = [link.target for links in package.links.values() for link in links if link.external]
    if package.zip.comment:
        addresses.append(package.zip.comment.decode("utf-8", errors="replace"))
    if addresses:
        # Addresses can hold folder paths and user names: checked, never stored.
        yield Segment(Part.METADATA, "\n".join(addresses), keep=False)


# The first element of each kind of main part.
_MAIN_ROOTS = frozenset({"document", "workbook", "presentation"})


def main_part(package: Package, root: str, holds: str) -> str:
    """The main part, seen to be of the kind the file is read as.

    `root` is its first element and `holds` the one that lists what the file contains. Without
    them a reader would end with nothing and call it read in full.
    """
    for link in package.links.get("", []):
        if link.kind == "officeDocument" and link.target in package.entries:
            _check_main(package, link.target, root, holds)
            return link.target
    raise Damaged("no main part")


def _check_main(package: Package, name: str, root: str, holds: str) -> None:
    first = None
    try:
        for element, _ in package.elements(name):
            if first is None:
                first = element
                if first != root:
                    if first in _MAIN_ROOTS:
                        raise WrongKind
                    break
            if element == holds:
                return
    except (TooLarge, *PART_ERRORS):
        return  # its reader says that this part could not be read
    raise Damaged("the main part is not what the name says")
