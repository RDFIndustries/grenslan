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


@pytest.mark.gate("D-G04")
def test_a_cell_keeps_its_formula_and_stored_value() -> None:
    cell = _cells(_read(xlsx_rich(), "Sales"))["B4"]
    assert (cell["formula"], cell["text"], cell["cached"], cell["value_type"]) == ("=SUM(B2:B3)", "5.5", True, "number")
    assert cell["sheet"] == "Sales"


@pytest.mark.gate("D-G04")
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


@pytest.mark.gate("D-G04")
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


def _raw_sheet(sheet_data: str, *, dimension: str = "A1", tail: str = "") -> bytes:
    """A one-sheet workbook ``Raw`` whose sheet XML is ``sheet_data`` with the given dimension and trailing parts."""
    import io

    import openpyxl
    from binary_fixtures import patch_zip

    workbook = openpyxl.Workbook()
    workbook.active.title = "Raw"
    buffer = io.BytesIO()
    workbook.save(buffer)
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

    def sheet(_: bytes) -> bytes:
        return (
            f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{main}"><dimension ref="{dimension}"/>'
            f"<sheetData>{sheet_data}</sheetData>{tail}</worksheet>"
        ).encode()

    return patch_zip(buffer.getvalue(), {"xl/worksheets/sheet1.xml": sheet}, {})


def test_a_number_past_the_float_range_is_not_a_number() -> None:
    cell = _cells(_read(_raw_sheet('<row r="1"><c r="A1"><v>1e999</v></c></row>'), "Raw"))["A1"]
    assert cell["value_type"] != "number"


@pytest.mark.gate("D-G04")
def test_literal_text_starting_with_equals_has_no_formula() -> None:
    data = '<row r="1"><c r="A1" t="inlineStr"><is><t>==== Totals</t></is></c></row>'
    cell = _cells(_read(_raw_sheet(data), "Raw"))["A1"]
    assert (cell["text"], cell["value_type"]) == ("==== Totals", "text")
    assert "formula" not in cell


def test_a_data_table_formula_keeps_its_stored_value_and_no_object_text() -> None:
    data = '<row r="1"><c r="A1"><f t="dataTable" ref="A1" dt2D="0" dtr="0" r1="B1"/><v>7</v></c></row>'
    cell = _cells(_read(_raw_sheet(data), "Raw"))["A1"]
    assert (cell["text"], cell["value_type"], cell["cached"]) == ("7", "number", True)
    assert "object at" not in str(cell.get("formula", ""))


@pytest.mark.gate("D-G04")
def test_a_text_formula_with_no_stored_value_invents_none() -> None:
    data = '<row r="1"><c r="A1" t="str"><f>B1</f></c><c r="B1" t="str"><f>C1</f><v></v></c></row>'
    cells = _cells(_read(_raw_sheet(data, dimension="A1:B1"), "Raw"))
    assert (cells["A1"]["cached"], "value_type" in cells["A1"]) == (False, False)
    assert (cells["B1"]["cached"], cells["B1"]["value_type"]) == (True, "text")


def test_a_wrong_dimension_drops_no_cells() -> None:
    data = "".join(
        f'<row r="{row}">' + "".join(f'<c r="{col}{row}"><v>{row}</v></c>' for col in "ABC") + "</row>"
        for row in (1, 2)
    )
    reply = _read(_raw_sheet(data, dimension="A1"), "Raw")
    assert sorted(_cells(reply)) == ["A1", "A2", "B1", "B2", "C1", "C2"]


def test_a_duration_is_an_iso_duration() -> None:
    import datetime
    import io

    import openpyxl

    workbook = openpyxl.Workbook()
    workbook.active.title = "Raw"
    workbook.active["A1"] = datetime.timedelta(days=1, hours=2)
    workbook.active["A1"].number_format = "[h]:mm:ss"
    buffer = io.BytesIO()
    workbook.save(buffer)
    cell = _cells(_read(buffer.getvalue(), "Raw"))["A1"]
    assert (cell["text"], cell["value_type"]) == ("P1DT2H", "date")


def test_merge_references_outside_the_a1_form_are_left_out() -> None:
    data = '<row r="1"><c r="A1"><v>1</v></c><c r="B2"><v>2</v></c></row>'
    merges = ("a1:b1", "$A$2:$B$2", "C3:D4")
    tail = '<mergeCells count="3">' + "".join(f'<mergeCell ref="{ref}"/>' for ref in merges) + "</mergeCells>"
    reply = _read(_raw_sheet(data, dimension="A1:B2", tail=tail), "Raw")
    assert reply["tables"][0]["merges"] == ["C3:D4"]  # type: ignore[index]


def test_many_merges_leave_room_for_the_cells() -> None:
    merges = "".join(f'<mergeCell ref="E{row}:F{row}"/>' for row in range(1, 20_001))
    data = '<row r="1"><c r="A1"><v>1</v></c></row>'
    tail = f'<mergeCells count="20000">{merges}</mergeCells>'
    reply = _read(_raw_sheet(data, tail=tail), "Raw", output_bytes=200_000)
    assert "A1" in _cells(reply)


def test_a_sheet_past_the_table_extent_keeps_its_cells_complete() -> None:
    from grenslan.extraction.protocol import MAX_TABLE_EXTENT

    far = MAX_TABLE_EXTENT + 5
    data = f'<row r="1"><c r="A1"><v>1</v></c></row><row r="{far}"><c r="A{far}"><v>2</v></c></row>'
    reply = _read(_raw_sheet(data), "Raw")
    assert reply.get("truncated") is not True
    assert any("table" in note for note in reply.get("notes", []))  # type: ignore[attr-defined]


def test_a_sheet_name_longer_than_excel_allows_is_listed_and_read() -> None:
    import warnings

    from grenslan.extraction.office import inspect_office

    long = "A sheet named well past the thirty-one limit"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        body = _named_sheets("Short", long)
    facts = inspect_office(body, "xlsx")
    assert [sheet["name"] for sheet in facts["office"]["sheets"]] == ["Short", long]  # type: ignore[index]
    assert facts.get("listing_truncated") is not True
    assert _cells(_read(body, long))["A1"]["sheet"] == long


def test_a_sheet_name_past_the_bound_marks_the_listing_cut() -> None:
    import warnings

    from grenslan.extraction.office import inspect_office

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        body = _named_sheets("Short", "x" * 300)
    facts = inspect_office(body, "xlsx")
    assert [sheet["name"] for sheet in facts["office"]["sheets"]] == ["Short"]  # type: ignore[index]
    assert facts["listing_truncated"] is True


def _named_sheets(*names: str) -> bytes:
    import io

    import openpyxl

    workbook = openpyxl.Workbook()
    workbook.active.title = names[0]
    for name in names[1:]:
        workbook.create_sheet(name)
    for name in names:
        workbook[name]["A1"] = "text"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize("target", ["[1]Sales!$A$1", "Elsewhere!$A$1"])
def test_a_defined_name_outside_the_workbooks_sheets_is_counted_not_listed(target: str) -> None:
    from binary_fixtures import patch_zip

    def add(data: bytes) -> bytes:
        named = f'<definedName name="Outside">{target}</definedName>'.encode()
        return data.replace(b"</definedNames>", named + b"</definedNames>")

    facts = workbook_facts(patch_zip(xlsx_rich(), {"xl/workbook.xml": add}, {}), max_items=100)
    assert [item["name"] for item in facts["named_ranges"]] == ["Total"]  # type: ignore[attr-defined]
    assert facts["other_names"] == 1
