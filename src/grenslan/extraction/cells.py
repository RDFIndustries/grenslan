"""A table cell's value: a JSON number only when the conversion loses nothing, otherwise its text (TC-029).

A cell is a number when its whole trimmed text is a plain decimal literal (an
optional minus sign, digits without leading zeros or grouping, an optional
fraction, no exponent) and the number prints back to exactly that text: an
integer within ±2^53, or a decimal whose shortest representation is the text.
``12.50`` keeps its trailing zero as text, ``1,000`` and ``1e3`` are text, and
an integer too large for a double is text. An empty or blank cell is blank.
"""

from __future__ import annotations

import re
from typing import Literal

type CellType = Literal["text", "number", "blank"]
type CellValue = str | int | float | None

_PLAIN = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_LARGEST_EXACT = 1 << 53


def typed(text: str) -> tuple[CellValue, CellType]:
    """The cell's value and type: a number only when it is exact, its own text otherwise, None when blank."""
    stripped = text.strip()
    if not stripped:
        return None, "blank"
    if _PLAIN.fullmatch(stripped):
        if "." not in stripped:
            whole = int(stripped)
            if abs(whole) <= _LARGEST_EXACT and str(whole) == stripped:
                return whole, "number"
        else:
            decimal = float(stripped)
            if repr(decimal) == stripped:
                return decimal, "number"
    return text, "text"
