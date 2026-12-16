"""Plain text, CSV and TSV parsing. Runs only inside the parser worker.

Plain text is split into paragraphs at blank lines; a paragraph longer than a
block holds continues in the next block. CSV and TSV are read with the
standard library's ``csv`` in strict mode, TSV without quoting: the first
row that is not blank is the header and gives the columns, each later row
that is not blank is a record numbered from one, and cells are joined with
tabs. Rows of different lengths are kept as they are. The header and records
are also the document's one table, whose rows are those blocks.
"""

from __future__ import annotations

import csv
import io
import re

from grenslan.extraction.document import DocumentBuilder, Malformed

_BLANK_LINE = re.compile(r"\n[ \t]*\n\s*")


def _lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def extract_text(text: str, builder: DocumentBuilder) -> None:
    for paragraph in _BLANK_LINE.split(_lines(text)):
        if not builder.add("paragraph", paragraph.strip(), split=True):
            return


def extract_delimited(text: str, builder: DocumentBuilder, delimiter: str) -> None:
    # A field longer than the whole reply could hold is cut by the reader, not read into memory first.
    csv.field_size_limit(max(1, builder.budget))
    # TSV has no quoting: a quotation mark is part of its cell.
    source = io.StringIO(text, newline="")
    if delimiter == ",":
        rows = csv.reader(source, delimiter=delimiter, strict=True)
    else:
        rows = csv.reader(source, delimiter=delimiter, strict=True, quoting=csv.QUOTE_NONE)
    record = 0
    table = _RecordTable(builder)
    try:
        for row in rows:
            if not row:
                continue
            if record == 0:
                builder.columns(row)
                added = table.add(row, "header")
            else:
                added = table.add(row, "record", record)
            record += 1
            if not added:
                return
    except csv.Error as error:
        if "field larger than field limit" in str(error):
            builder.mark_truncated()
            return
        raise Malformed(f"the content is not valid {'CSV' if delimiter == ',' else 'TSV'}: {error}") from error
    finally:
        table.finish()


class _RecordTable:
    """The table a CSV or TSV document is: its header and record blocks, in order, as rows."""

    def __init__(self, builder: DocumentBuilder) -> None:
        self._builder = builder
        self._first: int | None = None
        self._rows = 0
        self._columns = 0
        self._uncertain: list[int] = []

    def add(self, row: list[str], kind: str, record: int | None = None) -> bool:
        """Add ``row``'s block; a row that adds no block, being only whitespace, is not a row."""
        before = self._builder.block_count
        added = self._builder.add(kind, "\t".join(row), record=record)
        if self._builder.block_count > before:
            self._first = self._first or before + 1
            self._rows += 1
            self._columns = max(self._columns, len(row))
            if any("\t" in cell for cell in row):
                self._uncertain.append(self._rows)
        return added

    def finish(self) -> None:
        if self._first is not None:
            self._builder.table(
                self._first,
                None,
                self._rows,
                self._columns,
                [],
                records=True,
                uncertain_rows=tuple(self._uncertain),
            )
