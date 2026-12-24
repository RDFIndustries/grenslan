"""XLSX reading in the parser worker: one sheet per request, each formula beside the value the file stores (PC-045).

A sheet is read twice by openpyxl in read-only mode, once for formulas and once
for the values the file stores, with external links not loaded; nothing is
calculated. Read-only mode does not report merged ranges, hidden rows and
columns or table parts, so one streaming pass over the sheet's own XML, by
defusedxml with document type declarations forbidden, reads those. Every
non-empty cell in a visible row and column becomes a ``cell`` block: its text
is the stored value, its type the stored value's, and its formula as written.
A formula whose file stores no value has empty text and no type. Hidden rows
and columns are left out and named in a note; the sheet stops at the reply's
bound, and a note says through which row it was read.

``workbook_facts`` lists the sheets, defined names, table parts and the
content that is never read (charts, pivot tables, data connections, external
links) from the package's own XML, without loading a workbook.
"""

from __future__ import annotations

import datetime
import io
import json
import math
import re
import zipfile
from collections.abc import Iterable
from typing import IO
from xml.etree.ElementTree import ParseError

import defusedxml.ElementTree as SafeTree
from defusedxml import DefusedXmlException

from grenslan.extraction.document import DocumentBuilder, InvalidRequest, Malformed, Unsupported, clean
from grenslan.extraction.office import KIND, OfficePackage, parse_part
from grenslan.extraction.protocol import CELL_RANGE, MESSAGE_CHARS, METADATA_CHARS, SHEET_NAME_CHARS

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_COUNTED = {
    "charts": "drawingml.chart+xml",
    "pivots": "spreadsheetml.pivotTable+xml",
    "connections": "spreadsheetml.connections+xml",
    "external_links": "spreadsheetml.externalLink+xml",
}
_NAMED = re.compile(
    r"^(?:'((?:[^']|'')+)'|([^'!]+))!\$?([A-Z]{1,3})\$?([0-9]{1,7})(?::\$?([A-Z]{1,3})\$?([0-9]{1,7}))?$"
)
_REFERENCE = re.compile(r"^([A-Z]{1,3})([0-9]{1,7})$")


def column_letters(column: int) -> str:
    letters = ""
    while column > 0:
        column, remainder = divmod(column - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def column_number(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def _open(body: bytes) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(body))
    except (zipfile.BadZipFile, OSError, ValueError) as error:
        raise Malformed("the XLSX file is not a readable archive") from error


def _dimension(package: OfficePackage, part: str) -> str | None:
    with package.archive.open(part) as stream:
        for _, element in SafeTree.iterparse(stream, events=("start",), forbid_dtd=True):
            if element.tag == f"{_MAIN}dimension":
                return element.get("ref") or None
            if element.tag == f"{_MAIN}sheetData":
                return None
    return None


def workbook_facts(body: bytes, max_items: int) -> dict[str, object]:
    """The workbook's sheets, defined names and table parts, each list up to ``max_items``, and counts of what is
    never read: charts, pivot tables, data connections and external links."""
    truncated = False

    def bounded(items: list[dict[str, object]]) -> list[dict[str, object]]:
        nonlocal truncated
        if len(items) > max_items:
            truncated = True
        return items[:max_items]

    with _open(body) as archive:
        package = OfficePackage(archive)
        sheets = package.sheets()
        listed: list[dict[str, object]] = []
        tables: list[dict[str, object]] = []
        try:
            for name, hidden, part in sheets[: max_items + 1]:
                item: dict[str, object] = {"name": name, "hidden": hidden}
                if dimension := _dimension(package, part):
                    item["dimension"] = dimension
                listed.append(item)
                for _, kind, target, external in package.relationships(part):
                    if kind != KIND + "table" or external or target not in package.names:
                        continue
                    table = parse_part(package.read(target))
                    tables.append({
                        "name": clean(table.get("displayName") or table.get("name"))[:METADATA_CHARS] or "table",
                        "sheet": name,
                        "cells": table.get("ref", ""),
                    })  # fmt: skip
        except (ParseError, DefusedXmlException) as error:
            raise Malformed("an XLSX sheet is not well-formed XML") from error
        names: list[dict[str, object]] = []
        others = 0
        own = {name for name, _, _ in sheets}
        for defined in parse_part(package.read(package.main())).iter(f"{_MAIN}definedName"):
            name = defined.get("name", "")
            found = _NAMED.match((defined.text or "").strip())
            if name.startswith("_xlnm.") or found is None:
                others += 1
                continue
            sheet = found.group(1).replace("''", "'") if found.group(1) else found.group(2)
            if sheet not in own:
                others += 1  # another workbook's sheet, as [1]Sheet!A1, or one this workbook does not have
                continue
            cells = f"{found.group(3)}{found.group(4)}"
            if found.group(5):
                cells += f":{found.group(5)}{found.group(6)}"
            names.append({"name": clean(name)[:METADATA_CHARS], "sheet": sheet, "cells": cells})
        types = parse_part(package.read("[Content_Types].xml"))
        counts = dict.fromkeys(_COUNTED, 0)
        for override in types.iter(f"{_TYPES}Override"):
            content_type = override.get("ContentType", "")
            for key, suffix in _COUNTED.items():
                if content_type.endswith(suffix):
                    counts[key] += 1
    facts: dict[str, object] = {
        "sheets": bounded(listed),
        "named_ranges": bounded(names),
        "tables": bounded(tables),
        "other_names": others,
        **counts,
    }
    if truncated or len(sheets) > max_items:
        facts["listing_truncated"] = True
    return facts


def _ranges(numbers: Iterable[int]) -> list[str]:
    ordered = sorted(set(numbers))
    found: list[str] = []
    start = previous = None
    for number in [*ordered, None]:
        if previous is not None and number == previous + 1:
            previous = number
            continue
        if start is not None:
            found.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = number
    return found


def _hidden_note(name: str, rows: set[int], columns: set[int]) -> str | None:
    if not rows and not columns:
        return None
    parts = []
    if rows:
        parts.append(f"rows {', '.join(_ranges(rows))}")
    if columns:
        letters = ["-".join(column_letters(int(number)) for number in item.split("-")) for item in _ranges(columns)]
        parts.append(f"columns {', '.join(letters)}")
    note = f"Hidden {' and '.join(parts)} of sheet {name} are not read."
    if len(note) > MESSAGE_CHARS:
        note = note[: MESSAGE_CHARS - len(" and more.")].rsplit(",", 1)[0] + " and more."
    return note


def _layout(stream: IO[bytes]) -> tuple[set[int], set[int], list[str], set[str]]:
    """A sheet's hidden rows, hidden columns, merged ranges in A1 form, and the formula cells that store no value
    element at all, from one pass over its XML."""
    rows: set[int] = set()
    columns: set[int] = set()
    merges: list[str] = []
    unstored: set[str] = set()
    try:
        for _, element in SafeTree.iterparse(stream, events=("end",), forbid_dtd=True):
            tag = element.tag
            if tag == f"{_MAIN}row":
                if element.get("hidden") in ("1", "true") and (number := element.get("r", "")).isdigit():
                    rows.add(int(number))
                element.clear()
            elif tag == f"{_MAIN}c":
                if element.find(f"{_MAIN}f") is not None and element.find(f"{_MAIN}v") is None:
                    unstored.add(element.get("r", ""))
                element.clear()
            elif tag == f"{_MAIN}col" and element.get("hidden") in ("1", "true"):
                low, high = element.get("min", ""), element.get("max", "")
                if low.isdigit() and high.isdigit():
                    columns.update(range(int(low), min(int(high), 16384) + 1))
            elif tag == f"{_MAIN}mergeCell" and (ref := element.get("ref")) and CELL_RANGE.match(ref):
                merges.append(ref)
    except DefusedXmlException as error:
        raise Unsupported("Office XML parts that declare a document type are not processed") from error
    except ParseError as error:
        raise Malformed("an XLSX sheet is not well-formed XML") from error
    return rows, columns, merges, unstored


def _charts(package: OfficePackage, part: str) -> int:
    count = 0
    for _, kind, target, external in package.relationships(part):
        if kind == KIND + "drawing" and not external and target in package.names:
            count += sum(1 for item in package.relationships(target) if item[1] == KIND + "chart")
    return count


def _number(value: float | int) -> str:
    return str(value) if isinstance(value, int) else repr(value)


def _duration(value: datetime.timedelta) -> str:
    """An ISO 8601 duration, such as ``P1DT2H`` or ``-PT30M``."""
    seconds = value.total_seconds()
    sign, seconds = ("-" if seconds < 0 else ""), abs(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, rest = divmod(rest, 60)
    whole = f"{int(rest)}" if rest == int(rest) else f"{rest:g}"
    time = "".join(
        part
        for part, amount in ((f"{int(hours)}H", hours), (f"{int(minutes)}M", minutes), (f"{whole}S", rest))
        if amount
    )
    text = (f"{int(days)}D" if days else "") + (f"T{time}" if time else "")
    return f"{sign}P{text or 'T0S'}"


def _typed(value: object, data_type: str | None) -> tuple[str, str]:
    """A stored value's text and its type. A number beyond the float range is text, as JSON holds no infinity."""
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), "boolean"
    if data_type == "e":
        return str(value), "error"
    if isinstance(value, float) and not math.isfinite(value):
        return str(value), "text"
    if isinstance(value, int | float):
        return _number(value), "number"
    if isinstance(value, datetime.timedelta):
        return _duration(value), "date"
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat(), "date"
    return str(value), "text"


def _formula(value: object) -> str | None:
    """A formula cell's formula as written; a data table's has none to give."""
    if isinstance(value, str):
        return value
    text = getattr(value, "text", None)
    return text if isinstance(text, str) and text else None


def read_sheet(body: bytes, name: str, builder: DocumentBuilder) -> None:
    """Fill ``builder`` with sheet ``name`` of the XLSX in ``body``: its visible cells in row order, then its table."""
    import openpyxl  # only XLSX requests pay for importing openpyxl

    with _open(body) as archive:
        package = OfficePackage(archive)
        found = next(((hidden, part) for sheet, hidden, part in package.sheets() if sheet == name), None)
        if found is None:
            raise InvalidRequest(f"the workbook has no sheet named {name[:SHEET_NAME_CHARS]!r}")
        hidden, part = found
        with archive.open(part) as stream:
            hidden_rows, hidden_columns, merges, unstored = _layout(stream)
        charts = _charts(package, part)
    builder.hold(len(json.dumps(merges[: builder.max_items])) + 256)
    formulas = openpyxl.load_workbook(io.BytesIO(body), read_only=True, keep_links=False, data_only=False)
    values = openpyxl.load_workbook(io.BytesIO(body), read_only=True, keep_links=False, data_only=True)
    # A read-only sheet trusts its recorded dimension, which some generators write wrong; recount from the rows.
    formulas[name].reset_dimensions()
    values[name].reset_dimensions()
    first: int | None = None
    low_row = low_column = None
    high_row = high_column = 0
    last_complete = 0
    stopped = False
    try:
        for written, stored in zip(formulas[name].iter_rows(), values[name].iter_rows(), strict=False):
            row_number = None
            for formula_cell, value_cell in zip(written, stored, strict=False):
                row = getattr(formula_cell, "row", None)
                column = getattr(formula_cell, "column", None)
                if row is None or column is None or formula_cell.value is None:
                    continue
                row_number = row
                if row in hidden_rows or column in hidden_columns:
                    continue
                is_formula = formula_cell.data_type == "f"
                formula = _formula(formula_cell.value) if is_formula else None
                stored_value = value_cell.value if is_formula else formula_cell.value
                stored_type = value_cell.data_type if is_formula else formula_cell.data_type
                reference = f"{column_letters(column)}{row}"
                if stored_value is None:
                    # A string result written with no characters is stored, as the empty string; a formula with no
                    # value element stores nothing.
                    cached = stored_type == "str" and reference not in unstored
                    text, value_type = "", "text" if cached else None
                else:
                    cached = True
                    text, value_type = _typed(stored_value, stored_type)
                if not builder.cell_block(
                    name, reference, text, value_type=value_type, formula=formula, cached=cached, hidden=hidden
                ):
                    stopped = True
                    break
                first = first if first is not None else builder.block_count
                low_row = row if low_row is None else min(low_row, row)
                low_column = column if low_column is None else min(low_column, column)
                high_row, high_column = max(high_row, row), max(high_column, column)
            if stopped:
                break
            if row_number is not None:
                last_complete = row_number
    finally:
        formulas.close()
        values.close()
    if first is not None and low_row is not None and low_column is not None:
        builder.sheet_table(
            first, name, (low_row, low_column), high_row - low_row + 1, high_column - low_column + 1, merges
        )
    notes = [
        _hidden_note(name, hidden_rows, hidden_columns),
        f"The sheet was read through row {last_complete}; the rows after it are left out." if stopped else None,
        f"The sheet has {charts} charts; they are not read." if charts else None,
    ]
    builder.notes.extend(note for note in notes if note)
