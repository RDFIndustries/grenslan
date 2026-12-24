"""Deterministic quotation matching over stored text (TC-041, TC-055, AD-383, AD-384).

The text is a sequence of pieces, one per cited artifact (a document's text, a PDF page, a spreadsheet sheet or
an image frame), joined in order by the representation separator, so a quotation may run across blocks and across
pieces where the source's text continues from one to the next. Where it does not (a hidden slide or sheet left
out, pages or frames not selected between two that are), the pieces or blocks are joined by ``GAP`` instead, which
no occurrence may cross. An occurrence is reported from the first character of a block it covers to the last,
never starting or ending in the separator between blocks. Matching is exact by default. With normalization, the
transformations requested are applied in the order listed to both the quotation and the text, and a normalized
occurrence is mapped back to the characters of the text it came from; it is reported as normalized, never as
exact. At most ``MAX_OCCURRENCES`` occurrences are reported. No model is involved.

A finding never proves presence or absence from text that may not be the source's own (OCR or layout output) or
from text that was not read: an occurrence only in uncertain text, or no occurrence where uncertain text was read
or the scope was not read completely, is ``inconclusive``. ``mismatch`` is answered only when the whole scope was
read and all of it is certain.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import Literal

from grenslan.extraction.representation import SEPARATOR

__all__ = [
    "GAP",
    "LIMITATION",
    "MAX_OCCURRENCES",
    "Normalization",
    "Occurrence",
    "Piece",
    "finding",
    "normalize",
    "occurrences",
]

Normalization = Literal["whitespace", "line_breaks", "unicode_nfc"]

LIMITATION = (
    "A quotation check reports where the supplied text occurs in the stored representation; it says nothing about "
    "whether the text is true or what the source means."
)

GAP = "\uffff" * len(SEPARATOR)
"""Joins text that does not continue in the source; as long as the separator, so offsets are kept."""
MAX_OCCURRENCES = 256
"""The most occurrences one check reports; past it, the answer says it was cut."""

_SPACE_RUN = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Piece:
    """The text of one cited artifact in the scope, its blocks' (index, start, end) in that text, and which blocks
    are uncertain."""

    key: Hashable
    text: str
    blocks: tuple[tuple[int, int, int], ...]
    uncertain: frozenset[int]
    follows: bool = True
    """Whether the source's text continues into this piece from the previous one."""


@dataclass(frozen=True, slots=True)
class Occurrence:
    """Where one occurrence lies: (piece key, start, end) in each piece it spans, in order."""

    parts: tuple[tuple[Hashable, int, int], ...]
    uncertain: bool
    normalized: bool


def _whitespace(text: str) -> tuple[str, list[int]]:
    out: list[str] = []
    offsets: list[int] = []
    position = 0
    for run in _SPACE_RUN.finditer(text):
        out.append(text[position : run.start()])
        offsets.extend(range(position, run.start()))
        out.append(" ")
        offsets.append(run.start())
        position = run.end()
    out.append(text[position:])
    offsets.extend(range(position, len(text)))
    return "".join(out), [*offsets, len(text)]


def _line_breaks(text: str) -> tuple[str, list[int]]:
    out: list[str] = []
    offsets: list[int] = []
    index = 0
    while index < len(text):
        character = text[index]
        offsets.append(index)
        if character == "\r":
            out.append("\n")
            index += 2 if text.startswith("\r\n", index) else 1
            continue
        out.append(character)
        index += 1
    return "".join(out), [*offsets, len(text)]


def _segments(text: str) -> list[tuple[int, int]]:
    """``text`` split where NFC never composes across: each (start, end) normalizes on its own."""
    segments: list[tuple[int, int]] = []
    start = 0
    for index in range(1, len(text) + 1):
        if index == len(text):
            segments.append((start, index))
            break
        character = text[index]
        if unicodedata.combining(character):
            continue
        joined = unicodedata.normalize("NFC", text[start : index + 1])
        apart = unicodedata.normalize("NFC", text[start:index]) + unicodedata.normalize("NFC", character)
        if joined == apart:
            segments.append((start, index))
            start = index
    return segments


def _nfc(text: str) -> tuple[str, list[int]]:
    if unicodedata.is_normalized("NFC", text):
        return text, list(range(len(text) + 1))
    out: list[str] = []
    offsets: list[int] = []
    for start, end in _segments(text):
        normalized = unicodedata.normalize("NFC", text[start:end])
        out.append(normalized)
        offsets.extend([start] * len(normalized))
    return "".join(out), [*offsets, len(text)]


_STEPS = {"whitespace": _whitespace, "line_breaks": _line_breaks, "unicode_nfc": _nfc}


def normalize(text: str, steps: Sequence[Normalization]) -> tuple[str, list[int]]:
    """``text`` with ``steps`` applied in order, and for each of its characters, and one past its end, the offset
    in ``text`` it came from."""
    offsets = list(range(len(text) + 1))
    for step in steps:
        text, mapping = _STEPS[step](text)
        offsets = [offsets[index] for index in mapping]
    return text, offsets


def _occurrence(pieces: Sequence[Piece], starts: Sequence[int], span: tuple[int, int], normalized: bool) -> Occurrence:
    start, end = span
    parts: list[tuple[Hashable, int, int]] = []
    uncertain = False
    for piece, offset in zip(pieces, starts, strict=True):
        low, high = max(start, offset) - offset, min(end, offset + len(piece.text)) - offset
        # Only the characters of blocks are reported: an end in a separator is drawn back to the block before it,
        # and a start there forward to the block after it.
        covered = [(first, last) for _, first, last in piece.blocks if last > first and first < high and last > low]
        if not covered:
            continue
        low, high = max(low, covered[0][0]), min(high, covered[-1][1])
        if low >= high:
            continue
        parts.append((piece.key, low, high))
        uncertain = uncertain or any(
            index in piece.uncertain for index, first, last in piece.blocks if first < high and last > low
        )
    return Occurrence(tuple(parts), uncertain, normalized)


def _spans(text: str, quotation: str, limit: int) -> list[tuple[int, int]]:
    """Up to ``limit`` + 1 non-overlapping occurrences of ``quotation`` that cross no ``GAP``."""
    spans: list[tuple[int, int]] = []
    if not quotation:
        return spans
    start = text.find(quotation)
    while start != -1 and len(spans) <= limit:
        end = start + len(quotation)
        if GAP[0] not in text[start:end]:
            spans.append((start, end))
            start = text.find(quotation, end)
        else:
            start = text.find(quotation, start + 1)
    return spans


def occurrences(
    pieces: Sequence[Piece], quotation: str, steps: Sequence[Normalization] | None, *, limit: int = MAX_OCCURRENCES
) -> tuple[list[Occurrence], bool]:
    """The non-overlapping occurrences of ``quotation`` in ``pieces``, at most ``limit`` of them, and whether there
    were more: the exact ones, or when there are none and ``steps`` are given, the normalized ones."""
    starts: list[int] = []
    texts: list[str] = []
    position = 0
    for index, piece in enumerate(pieces):
        if index:
            texts.append(SEPARATOR if piece.follows else GAP)
        starts.append(position)
        texts.append(piece.text)
        position += len(piece.text) + len(SEPARATOR)
    joined = "".join(texts)
    spans = _spans(joined, quotation, limit)
    normalized = False
    if not spans and steps:
        text, offsets = normalize(joined, steps)
        wanted, _ = normalize(quotation, steps)
        spans = [(offsets[start], offsets[end]) for start, end in _spans(text, wanted, limit)]
        normalized = True
    found = [occurrence for span in spans if (occurrence := _occurrence(pieces, starts, span, normalized)).parts]
    return found[:limit], len(found) > limit


def finding(found: Sequence[Occurrence], *, complete: bool, any_uncertain: bool) -> str:
    """The finding for ``found`` in a scope read completely or not, holding uncertain text or not."""
    certain = [occurrence for occurrence in found if not occurrence.uncertain]
    if any(not occurrence.normalized for occurrence in certain):
        return "exact_match"
    if certain:
        return "normalized_match"
    if found:
        return "inconclusive"
    return "mismatch" if complete and not any_uncertain else "inconclusive"
