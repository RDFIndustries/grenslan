"""A validated document as text with locators, and selection, reading and finding in it, in the service.

The representation's text is the document's blocks joined by a blank line.
Offsets are zero-based, half-open Unicode code-point offsets into that text,
and each block's ``paragraph`` is its one-based position (TC-051). Headings
open sections, numbered from one in document order; a section runs to the
next heading of the same or a higher level, so it includes its subsections.

Nothing here parses content: the worker did that and the service checked its
reply (``grenslan.extraction.replies``). Reading and finding only slice and
search the checked text, so they run in the service (PC-062).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from grenslan.extraction.detect import declared_format
from grenslan.extraction.protocol import CONFIDENCE_METHODS
from grenslan.extraction.replies import Block, Document
from grenslan.providers.contract import Coverage, Locator, Range, Region, Selection

SEPARATOR = "\n\n"
SECTIONED = frozenset({"html", "xhtml", "markdown"})
PATHED = frozenset({"json", "xml"})
RECORDED = frozenset({"csv", "tsv"})
# Selection fields that belong to formats this processor does not handle.
FOREIGN = ("pages", "sheet", "cells", "slides", "region", "frames")


class SelectionError(Exception):
    """A selection the document's format does not have, or one that is not well formed."""


@dataclass(frozen=True, slots=True)
class Section:
    id: str
    heading: str
    level: int
    first: int
    """The index of the section's heading block."""
    end: int
    """The index after the section's last block."""


@dataclass(frozen=True, slots=True)
class Scope:
    """The blocks a selection covers, and the character bounds within them."""

    blocks: tuple[int, ...]
    start: int
    end: int
    locator: Locator


@dataclass(frozen=True, slots=True)
class Found:
    block: int
    start: int
    end: int
    before: str
    after: str


def _sections(blocks: tuple[Block, ...]) -> tuple[Section, ...]:
    """The sections in one pass: a heading closes every open section of its level or deeper."""
    opened: list[tuple[int, Block]] = []
    ends: dict[int, int] = {}
    open_stack: list[tuple[int, int]] = []  # (heading's block index, level)
    for index, block in enumerate(blocks):
        if block.kind != "heading":
            continue
        level = block.level or 1
        while open_stack and open_stack[-1][1] >= level:
            ends[open_stack.pop()[0]] = index
        open_stack.append((index, level))
        opened.append((index, block))
    for index, _ in open_stack:
        ends[index] = len(blocks)
    return tuple(
        Section(str(number), block.text, block.level or 1, index, ends[index])
        for number, (index, block) in enumerate(opened, 1)
    )


def _check_range(name: str, value: Range, lowest: int) -> None:
    if value.start < lowest or value.end < value.start:
        raise SelectionError(f"{name} must start at {lowest} or later and not end before it starts")


class Representation:
    def __init__(self, document: Document) -> None:
        self.document = document
        self.format = document.format
        self.blocks = document.blocks
        ranges = []
        position = 0
        for block in self.blocks:
            ranges.append(Range(position, position + len(block.text)))
            position += len(block.text) + len(SEPARATOR)
        self.ranges = tuple(ranges)
        self.text = SEPARATOR.join(block.text for block in self.blocks)
        self.sections = _sections(self.blocks) if self.format in SECTIONED else ()
        innermost: list[Section | None] = [None] * len(self.blocks)
        for section in self.sections:  # In document order, so a subsection overrides its parent.
            for index in range(section.first, section.end):
                innermost[index] = section
        self._innermost = tuple(innermost)

    @classmethod
    def of(cls, document: Document) -> Representation:
        return cls(document)

    def locator(self, index: int, start: int | None = None, end: int | None = None) -> Locator:
        """Block ``index``'s locator, for the whole block or the characters from ``start`` to ``end``."""
        block = self.blocks[index]
        whole = self.ranges[index]
        characters = Range(whole.start if start is None else start, whole.end if end is None else end)
        if block.path is not None:
            return Locator(type="path", path=block.path, paragraph=index + 1, character_range=characters)
        if block.kind == "value":
            return Locator(type="whole", paragraph=index + 1, character_range=characters)
        if block.record is not None:
            return Locator(type="record", record=block.record, paragraph=index + 1, character_range=characters)
        if block.page is not None:
            region = Region("points", *block.region) if block.region is not None else None
            return Locator(type="page", page=block.page, region=region, paragraph=index + 1, character_range=characters)
        section = self._innermost[index]
        return Locator(
            type="paragraph",
            paragraph=index + 1,
            section=section.id if section else None,
            heading=section.heading if section else None,
            character_range=characters,
        )

    def certainty(self, index: int) -> tuple[bool, float | None, str | None]:
        """Block ``index``'s certainty (TC-051): whether it is uncertain, and its confidence and method if measured."""
        block = self.blocks[index]
        if block.confidence is None:
            return block.uncertain, None, None
        return block.uncertain, block.confidence, CONFIDENCE_METHODS[0]

    def _primary(self, selection: Selection) -> tuple[int, ...] | None:
        """The blocks the selection's one primary selector covers, or None when it has none."""
        chosen = [
            name
            for name in ("section", "heading", "paragraphs", "path", "records")
            if getattr(selection, name) is not None
        ]
        if len(chosen) > 1:
            raise SelectionError("select by one of section, heading, paragraphs, path or records, not several")
        if not chosen:
            return None
        name = chosen[0]
        if name in ("section", "heading") and self.format not in SECTIONED:
            raise SelectionError(f"{self.format} content has no sections or headings to select")
        if name == "path" and self.format not in PATHED:
            raise SelectionError(f"{self.format} content has no paths to select")
        if name == "records" and self.format not in RECORDED:
            raise SelectionError(f"{self.format} content has no records to select")
        if name == "section":
            sections = [section for section in self.sections if section.id == selection.section]
        elif name == "heading":
            sections = [section for section in self.sections if section.heading == selection.heading]
        if name in ("section", "heading"):
            return tuple(sorted({index for section in sections for index in range(section.first, section.end)}))
        if name == "paragraphs":
            assert selection.paragraphs is not None  # noqa: S101 - chosen above
            _check_range("paragraphs", selection.paragraphs, 1)
            return tuple(range(selection.paragraphs.start - 1, min(selection.paragraphs.end - 1, len(self.blocks))))
        if name == "path":
            prefix = f"{selection.path}/"
            return tuple(
                index
                for index, block in enumerate(self.blocks)
                if block.path is not None and (block.path == selection.path or block.path.startswith(prefix))
            )
        assert selection.records is not None  # noqa: S101 - the only selector left
        _check_range("records", selection.records, 1)
        records = selection.records
        return tuple(
            index
            for index, block in enumerate(self.blocks)
            if block.record is not None and records.start <= block.record < records.end
        )

    def select(self, selection: Selection | None) -> Scope:
        """The scope of ``selection``: one primary selector, optionally narrowed by ``character_range``."""
        everything = (Locator(type="whole"), 0, len(self.text))
        if selection is None:
            return Scope(tuple(range(len(self.blocks))), everything[1], everything[2], everything[0])
        foreign = [name for name in FOREIGN if getattr(selection, name) not in (None, ())]
        if foreign:
            raise SelectionError(f"{self.format} content cannot be selected by {', '.join(foreign)}")
        primary = self._primary(selection)
        blocks = tuple(range(len(self.blocks))) if primary is None else primary
        start, end = 0, len(self.text)
        if selection.character_range is not None:
            _check_range("character_range", selection.character_range, 0)
            start, end = selection.character_range.start, selection.character_range.end
            blocks = tuple(
                index for index in blocks if self.ranges[index].start < end and self.ranges[index].end > start
            )
        if primary is None and selection.character_range is None:
            return Scope(blocks, *everything[1:], everything[0])
        if not blocks:
            return Scope((), 0, 0, Locator(type="offset", character_range=Range(start, start)))
        start = max(start, self.ranges[blocks[0]].start)
        end = min(end, self.ranges[blocks[-1]].end)
        return Scope(blocks, start, end, Locator(type="offset", character_range=Range(start, end)))

    def _pieces(self, scope: Scope) -> list[tuple[int, int, int]]:
        pieces = []
        for index in scope.blocks:
            start = max(self.ranges[index].start, scope.start)
            end = min(self.ranges[index].end, scope.end)
            if start < end:
                pieces.append((index, start, end))
        return pieces

    def read(self, scope: Scope, max_chars: int) -> tuple[list[tuple[int, int, int]], int | None]:
        """The (block, start, end) pieces of ``scope`` up to ``max_chars`` characters, and where the rest starts."""
        taken: list[tuple[int, int, int]] = []
        remaining = max_chars
        for index, start, end in self._pieces(scope):
            if remaining <= 0:
                return taken, start
            take = min(end - start, remaining)
            taken.append((index, start, start + take))
            remaining -= take
            if start + take < end:
                return taken, start + take
        return taken, None

    def find(
        self, scope: Scope, query: str, case_sensitive: bool, max_matches: int, context_chars: int
    ) -> tuple[list[Found], int | None]:
        """Literal matches of ``query`` in ``scope``, none spanning blocks, and where the next one starts if any."""
        pattern = re.compile(re.escape(query), 0 if case_sensitive else re.IGNORECASE)
        found: list[Found] = []
        for index, start, end in self._pieces(scope):
            block = self.ranges[index]
            for match in pattern.finditer(self.text, start, end):
                if len(found) == max_matches:
                    return found, match.start()
                found.append(
                    Found(
                        index,
                        match.start(),
                        match.end(),
                        self.text[max(block.start, match.start() - context_chars) : match.start()],
                        self.text[match.end() : min(block.end, match.end() + context_chars)],
                    )
                )
        return found, None


TRUNCATED = "The content is larger than the output limit or holds a value longer than its bound; the rest is left out."
NOTHING = "The selection matches nothing in the content."
_SAME_FORMAT = frozenset({"html", "xhtml"})


def mismatch(document: Document, media_type: str) -> str | None:
    """A note when the content's detected format differs materially from its declared media type."""
    declared = declared_format(media_type)
    if declared is None or declared == document.format or {declared, document.format} <= _SAME_FORMAT:
        return None
    essence = media_type.split(";")[0].strip().lower()
    return f"The content is {document.format}, although it was declared as {essence}."


def coverage(scope: Scope, following: int | None, document: Document, media_type: str) -> Coverage:
    """What a read or find of ``scope`` inspected: complete only when nothing follows and nothing was cut."""
    omitted = (Locator(type="offset", character_range=Range(following, scope.end)),) if following is not None else ()
    notes = (
        NOTHING if not scope.blocks else None,
        TRUNCATED if document.truncated else None,
        mismatch(document, media_type),
    )
    return Coverage(
        complete=following is None and not document.truncated,
        inspected=(scope.locator,),
        omitted=omitted,
        description=" ".join(note for note in notes if note) or None,
    )
