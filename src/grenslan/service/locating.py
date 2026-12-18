"""Text the service already holds for an artifact, and the span of it a public locator names (TC-038, TC-055).

A citation and a quotation check name an artifact whose stored text a locator's ``character_range`` indexes:
the ``text`` artifact of a document, web page, PDF page or spreadsheet sheet, whose offsets are those of its
representation's text, or the ``structured`` artifact holding one recognized frame of an image, whose blocks are
joined into text the same way. Every locator type a reading answers resolves back through that text here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.extraction.representation import Representation, SelectionError
from grenslan.providers import contract as pc

__all__ = ["EXCERPT_CHARS", "HeldText", "excerpt_of", "span_of"]

EXCERPT_CHARS = 500
"""The most characters of the located text a citation carries as its excerpt."""


@dataclass(frozen=True, slots=True)
class HeldText:
    """An artifact's stored text: the artifact a locator into it cites, the capture of its original, and the text."""

    artifact: dict[str, Any]
    """The cited artifact's descriptor."""
    capture: dict[str, Any]
    """The original's public ``Capture``."""
    representation: Representation
    frame_blocks: tuple[pc.OCRBlock, ...] | None = None
    """For one recognized frame of an image, its blocks in stored order; one representation block each."""
    frame: int | None = None
    """For one recognized frame of an image, its one-based number."""


def _selection(locator: Mapping[str, Any]) -> pc.Selection | None:
    """The selection naming what a sheet, slide, path or record locator names; None for other locators."""
    if "sheet" in locator:
        return pc.Selection(sheet=str(locator["sheet"]), cells=locator.get("cells"))
    if "slide" in locator:
        return pc.Selection(slides=(int(locator["slide"]),))
    if "path" in locator:
        return pc.Selection(path=str(locator["path"]))
    if "record" in locator:
        record = int(locator["record"])
        return pc.Selection(records=pc.Range(record, record + 1))
    return None


def _blocks_span(representation: Representation, blocks: tuple[int, ...]) -> tuple[int, int] | None:
    if not blocks:
        return None
    start, end = representation.ranges[blocks[0]].start, representation.ranges[blocks[-1]].end
    return (start, end) if start < end else None


def span_of(held: HeldText, locator: Mapping[str, Any]) -> tuple[int, int] | None:
    """The (start, end) characters of ``held``'s text that ``locator`` names, or None when it names none there.

    A ``character_range`` is taken as it is, within the text and within the block ``paragraph`` names when it
    names one; otherwise ``paragraph`` names one block, a sheet, slide, path or record locator the blocks it
    selects, and any other locator the whole text. An empty span names nothing, and so does a locator naming a
    page, sheet or frame other than the one ``held`` holds.
    """
    if _elsewhere(held, locator):
        return None
    representation = held.representation
    text = representation.text
    paragraph = locator.get("paragraph")
    block: tuple[int, int] | None = None
    if paragraph is not None:
        index = int(paragraph) - 1
        if not 0 <= index < len(representation.blocks):
            return None
        block = (representation.ranges[index].start, representation.ranges[index].end)
    characters = locator.get("character_range")
    if characters is not None:
        start, end = int(characters["start"]), int(characters["end"])
        if not 0 <= start < end <= len(text):
            return None
        if block is not None and not block[0] <= start < end <= block[1]:
            return None
        return start, end
    if block is not None:
        return block if block[0] < block[1] else None
    selection = _selection(locator)
    if selection is not None:
        try:
            scope = representation.select(selection)
        except SelectionError:
            return None
        return _blocks_span(representation, scope.blocks)
    return (0, len(text)) if text else None


def _elsewhere(held: HeldText, locator: Mapping[str, Any]) -> bool:
    """Whether ``locator`` names a page, sheet or frame other than the one ``held``'s artifact holds."""
    processing = held.artifact.get("processing") or {}
    material = {item["name"]: item["value"] for item in processing.get("material_configuration", ())}
    if "page" in locator and "page" in material and int(locator["page"]) != int(material["page"]):
        return True
    if "sheet" in locator and "sheet" in material and str(locator["sheet"]) != str(material["sheet"]):
        return True
    return "frame" in locator and held.frame is not None and int(locator["frame"]) != held.frame


def excerpt_of(held: HeldText, span: tuple[int, int]) -> str:
    """The first ``EXCERPT_CHARS`` characters of ``span`` in ``held``'s text."""
    start, end = span
    return held.representation.text[start : min(end, start + EXCERPT_CHARS)]
