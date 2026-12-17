"""The characters inside a layout region, taken from the PDF's own text (PyMuPDF), not from the layout model's.

Docling decides where blocks and cells are and in what order; the characters in them are the PDF's, so a minus
sign stays U+2212 and a superscript stays a superscript where Docling would substitute ``-`` or ``3``. A
character belongs to a region when its box's center lies inside the region. When a region's edge cuts a
character's box with between a quarter and three quarters of it on each side, whether it belongs is a guess,
and the match is reported as ambiguous so the block or cell can be marked uncertain.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

type Box = tuple[float, ...]
"""A character's box in points, top-left origin: x0, y0, x1, y1."""
type Region = tuple[float, float, float, float]
"""A region in points, top-left origin: x, y, width, height."""

LINE_BREAK = "\n"
_SPACES = re.compile(r"[^\S\n]+")
_ANY_SPACE = re.compile(r"\s+")


def _inside_share(box: Box, region: Region) -> float:
    x, y, width, height = region
    x0, y0, x1, y1 = box[0], box[1], box[2], box[3]
    area = (x1 - x0) * (y1 - y0)
    if area <= 0:
        return 0.0
    overlap_x = max(0.0, min(x1, x + width) - max(x0, x))
    overlap_y = max(0.0, min(y1, y + height) - max(y0, y))
    return overlap_x * overlap_y / area


def characters(region: Region, chars: Sequence[tuple[str, Box]]) -> tuple[str, bool]:
    """The characters of ``chars`` whose centers lie in ``region``, in their own order, and whether any
    character is cut by the region's edge so that its belonging is uncertain.

    A ``LINE_BREAK`` entry marks the end of a line of the page's text; runs of other whitespace become one space,
    and the result has no leading or trailing whitespace.
    """
    x, y, width, height = region
    kept: list[str] = []
    ambiguous = False
    for character, box in chars:
        if character == LINE_BREAK:
            if kept and kept[-1] != LINE_BREAK:
                kept.append(LINE_BREAK)
            continue
        center_x, center_y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if x <= center_x <= x + width and y <= center_y <= y + height:
            kept.append(character)
        if not character.isspace() and 0.25 < _inside_share(box, region) < 0.75:
            ambiguous = True
    text = "".join(kept)
    lines = [_SPACES.sub(" ", line).strip() for line in text.split(LINE_BREAK)]
    return LINE_BREAK.join(line for line in lines if line), ambiguous


def differs(ours: str, theirs: str) -> bool:
    """Whether two texts differ in anything but whitespace."""
    return _ANY_SPACE.sub("", ours) != _ANY_SPACE.sub("", theirs)
