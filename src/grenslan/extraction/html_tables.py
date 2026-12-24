"""HTML tables as cells, with their spans. Runs only inside the parser worker.

Trafilatura keeps a table's rows in its main content but not its cells'
spans: a spanned cell becomes one cell followed by empty ones. Each table it
kept is matched, in document order, to the first later table in the source
whose non-empty cell texts, its caption first, are the same; that source
table's own rows (not a nested table's) are laid out by HTML's table model:
a cell takes the first column its row's earlier cells and the rows spanning
from above leave free. A table with no match keeps Trafilatura's grid, every
cell marked uncertain, so no cell is ever silently in another's column.

``rowspan="0"`` (to the end of its row group) is read as reaching the end of
the table and marks the cell uncertain. Spans are capped at HTML's own limits
(1000 columns, 65534 rows) and at the table's last row. Cells past the
reply's item limit are not laid out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import trafilatura.utils
from lxml import etree

from grenslan.extraction.document import DocumentBuilder, clean

_MAX_COLUMN_SPAN = 1000
_MAX_ROW_SPAN = 65534
_DIGITS = re.compile(r"\s*([0-9]+)")


@dataclass
class ExtractedTable:
    """A table Trafilatura kept: the block of each row it added, and each row's cell texts."""

    rows: list[list[str]] = field(default_factory=list)
    blocks: list[int | None] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Cell:
    text: str
    header: bool
    row_span: int
    column_span: int
    uncertain: bool


def _span(value: str | None, cap: int) -> tuple[int, bool]:
    """A span attribute's value and whether it was zero; HTML reads leading digits and treats the rest as 1."""
    match = _DIGITS.match(value or "")
    if match is None:
        return 1, False
    number = int(match.group(1)[:7])
    if number == 0:
        return 1, True
    return min(number, cap), False


def _own_rows(table: etree._Element) -> list[etree._Element]:
    rows: list[etree._Element] = []
    for child in table:
        if child.tag == "tr":
            rows.append(child)
        elif child.tag in ("thead", "tbody", "tfoot"):
            rows.extend(row for row in child if row.tag == "tr")
    return rows


def _caption(table: etree._Element) -> str | None:
    for child in table:
        if child.tag == "caption":
            return clean("".join(child.itertext())) or None
    return None


def _source_rows(table: etree._Element) -> list[list[tuple[str, bool, int, int, bool]]]:
    """Each row's cells: text, whether a header cell, row span, column span, and whether a zero row span."""
    rows = []
    for row in _own_rows(table):
        cells = []
        for cell in row:
            if cell.tag not in ("td", "th"):
                continue
            row_span, to_end = _span(cell.get("rowspan"), _MAX_ROW_SPAN)
            column_span, _ = _span(cell.get("colspan"), _MAX_COLUMN_SPAN)
            cells.append((clean("".join(cell.itertext())), cell.tag == "th", row_span, column_span, to_end))
        rows.append(cells)
    return rows


def _texts(caption: str | None, rows: list[list[str]]) -> list[str]:
    found = [caption] if caption else []
    found.extend(text for row in rows for text in row if text)
    return found


def _laid_out(
    rows: list[list[tuple[str, bool, int, int, bool]]], limit: int
) -> tuple[list[tuple[int, int, _Cell]], int]:
    """At most ``limit`` cells at their one-based row and column by HTML's table model, and the column count.

    The rows spanning from above are kept sorted by column, and a row's cells take columns left to right, so
    one pass over them places the row. From the first cell that overlaps a span from above, the row is uncertain.
    """
    placed: list[tuple[int, int, _Cell]] = []
    spanning: list[tuple[int, int, int]] = []  # first column, last column, last row; disjoint, sorted
    columns = 0
    last_row = len(rows)
    for number, row in enumerate(rows, start=1):
        if not row:
            continue
        spanning = [span for span in spanning if span[2] >= number]
        column, next_span, added, crossed = 1, 0, [], False
        for text, header, row_span, column_span, to_end in row:
            if len(placed) >= limit:
                return placed, columns
            while next_span < len(spanning) and spanning[next_span][0] <= column:
                column = max(column, spanning[next_span][1] + 1)
                next_span += 1
            # A cell whose columns reach into a slot a cell above still spans overlaps it: the model places it,
            # but not cleanly, so it and the rest of its row are uncertain.
            crossed = crossed or (next_span < len(spanning) and spanning[next_span][0] <= column + column_span - 1)
            row_span = last_row - number + 1 if to_end else min(row_span, last_row - number + 1)
            placed.append((number, column, _Cell(text, header, row_span, column_span, to_end or crossed)))
            if row_span > 1:
                added.append((column, column + column_span - 1, number + row_span - 1))
            column += column_span
            columns = max(columns, column - 1)
        spanning = sorted(spanning + added)
    return placed, columns


class SourceTables:
    """The source document's tables, in document order, for matching the tables Trafilatura kept."""

    def __init__(self, data: bytes) -> None:
        tree = trafilatura.utils.load_html(data)
        self._tables: list[etree._Element] = [] if tree is None else list(tree.iter("table"))
        self._next = 0

    def add(self, builder: DocumentBuilder, extracted: ExtractedTable) -> None:
        """Add ``extracted`` to ``builder`` as a table, with its source's spans when its source is found."""
        first = next((index for index, block in enumerate(extracted.blocks) if block is not None), None)
        if first is None:
            return
        wanted = _texts(None, extracted.rows)
        for index in range(self._next, len(self._tables)):
            table = self._tables[index]
            caption = _caption(table)
            rows = _source_rows(table)
            texts = [[cell[0] for cell in row] for row in rows]
            if wanted not in (_texts(caption, texts), _texts(None, texts)):
                continue
            self._next = index + 1
            self._add_source(builder, extracted, caption, rows)
            return
        block = extracted.blocks[first]
        assert block is not None  # noqa: S101 - found above
        builder.table_from_rows(block, None, extracted.rows, uncertain=True)

    @staticmethod
    def _add_source(
        builder: DocumentBuilder,
        extracted: ExtractedTable,
        caption: str | None,
        rows: list[list[tuple[str, bool, int, int, bool]]],
    ) -> None:
        # Trafilatura gives a caption a row of its own, first; the table's own rows start after it.
        skip = 1 if caption is not None and extracted.rows and extracted.rows[0][:1] == [caption] else 0
        blocks = [block for block in extracted.blocks[skip:] if block is not None]
        if not blocks or not rows:
            return
        placed, columns = _laid_out(rows, builder.cell_room + 1)
        cells = [
            builder.cell(
                number,
                column,
                cell.text,
                header=cell.header,
                row_span=cell.row_span,
                column_span=cell.column_span,
                uncertain=cell.uncertain,
            )
            for number, column, cell in placed
        ]
        builder.table(blocks[0], caption, len(rows), max(columns, 1), cells)
