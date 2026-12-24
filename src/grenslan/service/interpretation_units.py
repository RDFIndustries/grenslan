"""The units a selection is interpreted in: each sent to a model whole, each answered by one generated item.

A unit is a run of consecutive blocks within one locator: a page, a sheet, a
slide, or, for a document without those, a run of paragraphs. Blocks are packed
in order while the unit stays within the model's input limit, counted in UTF-8
bytes, and a unit never spans two pages, sheets or slides. A page, sheet or
slide too large for one unit is divided between paragraphs, and each part's
locator adds its character range. A single paragraph larger than the limit is
never cut: it becomes a unit of its own, marked ``oversized``, whose text is
answered while nothing is sent for it. A selection with no text at all (a
scanned page read without OCR, for instance) is reported as uncovered, so
nothing is generated from nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import IssueCode
from grenslan.extraction.representation import SEPARATOR, Representation, Scope
from grenslan.service.documents import locator_wire

_GroupKey = tuple[str, Any] | None


@dataclass(frozen=True, slots=True)
class Unit:
    locator: dict[str, Any]
    """The public locator of what the unit covers."""
    blocks: tuple[int, ...]
    """The representation's blocks the unit holds, in order."""
    text: str
    start: int
    end: int
    """The unit's character range in the representation's text."""
    oversized: str | None = None
    """Why the unit, one paragraph larger than the model's input limit, is not sent; None for a unit that is."""


@dataclass(frozen=True, slots=True)
class Uncovered:
    """Selected content no unit holds, and why."""

    locator: dict[str, Any]
    reason: str
    code: IssueCode


def _key(representation: Representation, block: int) -> _GroupKey:
    found = representation.blocks[block]
    if found.page is not None:
        return ("page", found.page)
    if found.sheet is not None:
        return ("sheet", found.sheet)
    if found.slide is not None:
        return ("slide", found.slide)
    return None


def _locator(key: _GroupKey, start: int, end: int, *, ranged: bool) -> dict[str, Any]:
    characters = {"start": start, "end": end}
    if key is None:
        return {"type": "offset", "character_range": characters}
    kind, value = key
    locator: dict[str, Any] = {"type": kind, kind: value}
    if ranged:
        locator["character_range"] = characters
    return locator


def text_units(
    representation: Representation, scope: Scope, max_bytes: int, *, page: int | None = None
) -> tuple[list[Unit], list[Uncovered]]:
    """The units of ``scope`` within ``max_bytes`` each, and what no unit holds.

    ``page`` names the page a one-page representation holds, so a page without any text is reported by its number.
    """
    pieces, _ = representation.read(scope, len(representation.text) + 1)
    pieces = [piece for piece in pieces if representation.text[piece[1] : piece[2]].strip()]
    if not pieces:
        if page is not None:
            where: dict[str, Any] = {"type": "page", "page": page}
            reason = "there is no text to interpret on this page"
        else:
            where = locator_wire(scope.locator)
            reason = "there is no text to interpret in the selection"
        return [], [Uncovered(where, reason, IssueCode.EXTRACTION_FAILED)]
    groups: list[tuple[_GroupKey, list[tuple[int, int, int]]]] = []
    for piece in pieces:
        key = _key(representation, piece[0])
        if key is None and page is not None:
            key = ("page", page)
        if groups and groups[-1][0] == key:
            groups[-1][1].append(piece)
        else:
            groups.append((key, [piece]))
    units: list[Unit] = []
    uncovered: list[Uncovered] = []
    for key, members in groups:
        runs: list[list[tuple[int, int, int]]] = []
        reasons: dict[int, str] = {}
        current: list[tuple[int, int, int]] = []
        size = 0
        divided = False
        for block, start, end in members:
            length = len(representation.text[start:end].encode("utf-8"))
            if length > max_bytes:
                divided = True
                if current:
                    runs.append(current)
                    current, size = [], 0
                runs.append([(block, start, end)])
                reasons[len(runs) - 1] = (
                    f"paragraph {block + 1} is larger than the model's input limit of {max_bytes} bytes and was not "
                    "sent; its text is returned without a reading"
                )
                continue
            added = length + (len(SEPARATOR.encode("utf-8")) if current else 0)
            if current and size + added > max_bytes:
                runs.append(current)
                current, size, added = [], 0, length
            current.append((block, start, end))
            size += added
        if current:
            runs.append(current)
        ranged = divided or len(runs) > 1
        for number, run in enumerate(runs):
            start, end = run[0][1], run[-1][2]
            text = SEPARATOR.join(representation.text[s:e] for _, s, e in run)
            locator = _locator(key, start, end, ranged=ranged)
            blocks = tuple(block for block, _, _ in run)
            units.append(Unit(locator, blocks, text, start, end, oversized=reasons.get(number)))
    return units, uncovered
