"""A document's tables as provider-contract tables: typed cells, locators, a selection and the item bound.

A table is in a selection when its first row's block is; a CSV or TSV
document's one table keeps the rows whose blocks are, with its header row
whenever any record is kept. Each cell is located by its table's block and
its own spreadsheet-style reference (``B2`` is the second column of the
second row), and typed by ``cells.typed``: header cells are always text.

A records table's cells are its blocks split at tabs; a row the worker named
uncertain, one where a cell holds a tab, marks its cells uncertain, as does
every row after the last uncertain row the worker could list, and a row cut
at the protocol's block bound.

Cells are listed in order, from ``start``, up to ``max_items``; the index of
the first cell left out is returned for the caller's continuation.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from grenslan.extraction.cells import typed
from grenslan.extraction.protocol import MAX_BLOCK_CHARS
from grenslan.extraction.replies import DocTable, TableCell
from grenslan.extraction.representation import Representation, Scope
from grenslan.providers.contract import Cell, Coverage, Locator, Processing, Region, Table, TableResult

TABLE_FORMATS = ("html", "xhtml", "markdown", "csv", "tsv")
_INCOMPLETE = "A table has more cells than the parser could list; the rest of that table is not described."
_MORE = "More cells follow than max_items allows."


def reference(row: int, column: int) -> str:
    """The spreadsheet-style reference of a cell: its column's letters, then its row."""
    letters = ""
    while column > 0:
        column, remainder = divmod(column - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return f"{letters}{row}"


def _record_cells(representation: Representation, table: DocTable, rows: set[int]) -> Iterator[tuple[TableCell, int]]:
    """A records table's cells and the block each row is, for the rows in ``rows``."""
    last_listed = max(table.uncertain_rows, default=0)
    uncertain = set(table.uncertain_rows)
    for row in sorted(rows):
        index = table.block - 1 + row - 1
        text_of_row = representation.blocks[index].text
        # A row as long as the block bound was cut there, so its last cells may be missing or short.
        unsure = row in uncertain or (not table.complete and row > last_listed) or len(text_of_row) >= MAX_BLOCK_CHARS
        for column, text in enumerate(text_of_row.split("\t"), start=1):
            yield TableCell(row, column, text, header=row == 1, uncertain=unsure), index


def _rows_in_scope(table: DocTable, scope: set[int]) -> set[int]:
    rows = {row for row in range(1, table.rows + 1) if table.block - 1 + row - 1 in scope}
    if rows and 1 not in rows:
        rows.add(1)
    return rows


def _cells(representation: Representation, table: DocTable, scope: set[int]) -> Iterator[tuple[TableCell, int]]:
    if table.records:
        yield from _record_cells(representation, table, _rows_in_scope(table, scope))
    elif table.block - 1 in scope:
        for cell in table.cells:
            yield cell, table.block - 1


def _cell_locator(representation: Representation, cell: TableCell, block: int) -> Locator:
    """The cell's locator: its row block's, narrowed to the cell's reference and, when it has one, its region."""
    locator = replace(representation.locator(block), character_range=None, cells=reference(cell.row, cell.column))
    if cell.region is None:
        return locator
    return replace(locator, region=Region("points", *cell.region))


def _cell(representation: Representation, cell: TableCell, block: int) -> Cell:
    value, value_type = typed(cell.text)
    if cell.header and value_type == "number":
        value, value_type = cell.text, "text"
    return Cell(
        row=cell.row,
        column=cell.column,
        locator=_cell_locator(representation, cell, block),
        value=value,
        value_type=value_type,
        row_span=cell.row_span,
        column_span=cell.column_span,
        header=cell.header,
        uncertain=cell.uncertain,
    )


def tables_of(
    representation: Representation, scope: Scope, processing: Processing, max_items: int, start: int = 0
) -> tuple[TableResult, int | None]:
    """The tables in ``scope``, their cells from the ``start``-th up to ``max_items``, and the next cell's index.

    The index is None when every cell in scope is listed.
    """
    in_scope = set(scope.blocks)
    tables: list[Table] = []
    position = 0
    following: int | None = None
    incomplete = False
    for table in representation.document.tables:
        listed: list[Cell] = []
        any_cell = False
        for cell, block in _cells(representation, table, in_scope):
            any_cell = True
            if position >= start:
                if len(listed) + sum(len(item.cells) for item in tables) >= max_items:
                    following = position
                    break
                listed.append(_cell(representation, cell, block))
            position += 1
        if any_cell and listed:
            tables.append(
                Table(
                    locator=replace(representation.locator(table.block - 1), character_range=None),
                    cells=tuple(listed),
                    processing=processing,
                    title=table.title,
                    row_count=table.rows,
                    column_count=table.columns,
                )
            )
            incomplete = incomplete or not table.complete
        if following is not None:
            break
    notes = [note for note, applies in ((_INCOMPLETE, incomplete), (_MORE, following is not None)) if applies]
    coverage = Coverage(
        complete=not notes,
        inspected=(scope.locator,),
        omitted=(scope.locator,) if following is not None else (),
        description=" ".join(notes) or None,
    )
    return TableResult(tables=tuple(tables), coverage=coverage), following
