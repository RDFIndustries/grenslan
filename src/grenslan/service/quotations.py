"""Deterministic quotation matching over stored text (TC-041, TC-055, AD-383, AD-384).

The text is a sequence of pieces, one per cited artifact (a document's text, a PDF page, a spreadsheet sheet or
an image frame), joined in order by the representation separator, so a quotation may run across blocks and across
pieces. Matching is exact by default. With normalization, the transformations requested are applied in the order
listed to both the quotation and the text, and a normalized occurrence is mapped back to the characters of the
text it came from; it is reported as normalized, never as exact. No model is involved.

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

__all__ = ["LIMITATION", "Normalization", "Occurrence", "Piece", "finding", "normalize", "occurrences"]

Normalization = Literal["whitespace", "line_breaks", "unicode_nfc"]

LIMITATION = (
    "A quotation check reports where the supplied text occurs in the stored representation; it says nothing about "
    "whether the text is true or what the source means."
)

_SPACE_RUN = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Piece:
    """The text of one cited artifact in the scope, its blocks' (index, start, end) in that text, and which blocks
    are uncertain."""

    key: Hashable
    text: str
    blocks: tuple[tuple[int, int, int], ...]
    uncertain: frozenset[int]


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


def _spans(text: str, quotation: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    if not quotation:
        return spans
    start = text.find(quotation)
    while start != -1:
        spans.append((start, start + len(quotation)))
        start = text.find(quotation, start + len(quotation))
    return spans


def _occurrence(pieces: Sequence[Piece], starts: Sequence[int], span: tuple[int, int], normalized: bool) -> Occurrence:
    start, end = span
    parts: list[tuple[Hashable, int, int]] = []
    uncertain = False
    for piece, offset in zip(pieces, starts, strict=True):
        low, high = max(start, offset) - offset, min(end, offset + len(piece.text)) - offset
        if low >= high:
            continue
        parts.append((piece.key, low, high))
        uncertain = uncertain or any(
            index in piece.uncertain for index, first, last in piece.blocks if first < high and last > low
        )
    return Occurrence(tuple(parts), uncertain, normalized)


def occurrences(pieces: Sequence[Piece], quotation: str, steps: Sequence[Normalization] | None) -> list[Occurrence]:
    """Every non-overlapping occurrence of ``quotation`` in ``pieces``: the exact ones, or when there are none and
    ``steps`` are given, the normalized ones."""
    starts: list[int] = []
    position = 0
    for piece in pieces:
        starts.append(position)
        position += len(piece.text) + len(SEPARATOR)
    joined = SEPARATOR.join(piece.text for piece in pieces)
    found = [_occurrence(pieces, starts, span, False) for span in _spans(joined, quotation)]
    if found or not steps:
        return [occurrence for occurrence in found if occurrence.parts]
    text, offsets = normalize(joined, steps)
    wanted, _ = normalize(quotation, steps)
    spans = [(offsets[start], offsets[end]) for start, end in _spans(text, wanted)]
    normalized = [_occurrence(pieces, starts, span, True) for span in spans]
    return [occurrence for occurrence in normalized if occurrence.parts]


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
