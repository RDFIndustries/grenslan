"""XLSX reading in the parser worker: one sheet at a time, formulas beside the values the file stores."""

from __future__ import annotations

import pytest
from binary_fixtures import with_external_link, xlsx_file, xlsx_rich, xlsx_wide

from grenslan.extraction.document import DocumentBuilder, InvalidRequest
from grenslan.extraction.office_xlsx import read_sheet, workbook_facts


def _read(body: bytes, name: str, output_bytes: int = 1 << 20) -> dict[str, object]:
    builder = DocumentBuilder("xlsx", output_bytes=output_bytes, max_items=1000)
    read_sheet(body, name, builder)
    return builder.reply()


def _cells(reply: dict[str, object]) -> dict[str, dict[str, object]]:
    return {str(block["cell"]): block for block in reply["blocks"]}  # type: ignore[attr-defined]


def test_workbook_facts_list_sheets_hidden_names_and_tables() -> None:
    facts = workbook_facts(xlsx_rich(), max_items=100)
    assert facts["sheets"] == [
        {"name": "Sales", "hidden": False, "dimension": "A1:D9"},
        {"name": "Hidden", "hidden": True, "dimension": "A1:A1"},
    ]
    assert facts["named_ranges"] == [{"name": "Total", "sheet": "Sales", "cells": "B4"}]
    assert facts["tables"] == [{"name": "Items", "sheet": "Sales", "cells": "A1:B3"}]


def test_a_cell_keeps_its_formula_and_stored_value() -> None:
    cell = _cells(_read(xlsx_rich(), "Sales"))["B4"]
    assert (cell["formula"], cell["text"], cell["cached"], cell["value_type"]) == ("=SUM(B2:B3)", "5.5", True, "number")
    assert cell["sheet"] == "Sales"


def test_a_formula_without_a_stored_value_invents_none() -> None:
    cell = _cells(_read(xlsx_rich(), "Sales"))["B5"]
    assert (cell["formula"], cell["text"], cell["cached"]) == ("=B4*2", "", False)
    assert "value_type" not in cell


def test_a_formula_storing_the_empty_string_is_text() -> None:
    cell = _cells(_read(xlsx_rich(), "Sales"))["B6"]
    assert (cell["text"], cell["cached"], cell["value_type"]) == ("", True, "text")


def test_values_are_typed() -> None:
    cells = _cells(_read(xlsx_rich(), "Sales"))
    assert (cells["B2"]["text"], cells["B2"]["value_type"]) == ("3", "number")
    assert (cells["B3"]["text"], cells["B3"]["value_type"]) == ("2.5", "number")
    assert (cells["A2"]["text"], cells["A2"]["value_type"]) == ("Pens", "text")
    assert "formula" not in cells["B2"]


def test_dates_are_iso_and_errors_are_typed() -> None:
    cells = _cells(_read(xlsx_rich(), "Sales"))
    assert (cells["C2"]["text"], cells["C2"]["value_type"]) == ("2026-01-02T00:00:00", "date")
    assert (cells["C3"]["text"], cells["C3"]["value_type"]) == ("#DIV/0!", "error")


def test_merges_become_the_tables_merges() -> None:
    reply = _read(xlsx_rich(), "Sales")
    tables: list[dict[str, object]] = reply["tables"]  # type: ignore[assignment]
    (table,) = tables
    assert table["sheet"] is True
    assert table["merges"] == ["A7:B8"]
    assert (table["origin"], table["rows"], table["columns"]) == ([1, 1], 7, 3)
    assert table["title"] == "Sales"


def test_hidden_rows_and_columns_are_skipped_and_named() -> None:
    reply = _read(xlsx_rich(), "Sales")
    cells = _cells(reply)
    assert "D2" not in cells
    assert "A9" not in cells
    assert "Hidden rows 9 and columns D of sheet Sales are not read." in reply["notes"]  # type: ignore[operator]


def test_a_hidden_sheet_named_is_read_and_marked() -> None:
    blocks: list[dict[str, object]] = _read(xlsx_rich(), "Hidden")["blocks"]  # type: ignore[assignment]
    (block,) = blocks
    assert (block["text"], block["hidden"]) == ("behind", True)


def test_an_unknown_sheet_is_an_invalid_request() -> None:
    with pytest.raises(InvalidRequest, match="no sheet named 'Nope'"):
        _read(xlsx_rich(), "Nope")


def test_a_sheet_past_the_reply_bound_is_partial_with_its_last_row() -> None:
    reply = _read(xlsx_wide(400, 10), "Wide", output_bytes=60_000)
    assert reply["truncated"] is True
    blocks = reply["blocks"]
    assert 0 < len(blocks) < 4000  # type: ignore[arg-type]
    (note,) = [note for note in reply["notes"] if "read through row" in note]  # type: ignore[attr-defined]
    last_row = int(note.split("row ")[1].split(";")[0])
    assert all(int(str(block["cell"])[1:]) <= last_row + 1 for block in blocks)  # type: ignore[attr-defined]
    assert reply["tables"]  # the partial sheet keeps its table


def test_external_links_are_counted_and_not_followed() -> None:
    facts = workbook_facts(with_external_link(xlsx_file()), max_items=100)
    assert facts["external_links"] == 1
    assert _cells(_read(with_external_link(xlsx_file()), "Sheet 1"))["A1"]["formula"] == "=SUM(1,2)"


def test_the_listing_stops_at_the_item_limit() -> None:
    facts = workbook_facts(xlsx_file(sheets=5), max_items=2)
    assert len(facts["sheets"]) == 2  # type: ignore[arg-type]
    assert facts["listing_truncated"] is True
