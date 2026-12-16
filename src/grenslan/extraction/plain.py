"""Plain text, CSV and TSV parsing. Runs only inside the parser worker.

Plain text is split into paragraphs at blank lines; a paragraph longer than a
block holds continues in the next block. CSV and TSV are read with the
standard library's ``csv`` in strict mode, TSV without quoting: the first
row that is not blank is the header and gives the columns, each later row
that is not blank is a record numbered from one, and cells are joined with
tabs. Rows of different lengths are kept as they are.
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
    try:
        for row in rows:
            if not row:
                continue
            if record == 0:
                builder.columns(row)
                added = builder.add("header", "\t".join(row))
            else:
                added = builder.add("record", "\t".join(row), record=record)
            record += 1
            if not added:
                return
    except csv.Error as error:
        if "field larger than field limit" in str(error):
            builder.mark_truncated()
            return
        raise Malformed(f"the content is not valid {'CSV' if delimiter == ',' else 'TSV'}: {error}") from error
