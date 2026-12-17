"""Tables as structured cells: typing, each format's extraction, spans and bounds (TC-029, PC-044)."""

from __future__ import annotations

import pytest

from grenslan.extraction.cells import typed
from grenslan.extraction.document import DocumentBuilder
from grenslan.extraction.html import extract_html
from grenslan.extraction.markdown import extract_markdown
from grenslan.extraction.plain import extract_delimited
from grenslan.extraction.protocol import PROTOCOL_VERSION, ProtocolViolation
from grenslan.extraction.replies import DocTable, Document, TableCell, document_bytes, parse_reply

pytestmark = pytest.mark.gate("D-G05")


def built(format: str, max_items: int = 1000, output_bytes: int = 1 << 20) -> DocumentBuilder:
    return DocumentBuilder(format, output_bytes=output_bytes, max_items=max_items)


def document(builder: DocumentBuilder) -> Document:
    found = parse_reply(document_bytes_of(builder), max_items=100_000)
    assert isinstance(found, Document)
    return found


def document_bytes_of(builder: DocumentBuilder) -> bytes:
    import json

    return json.dumps(builder.reply()).encode()


def grid(table: DocTable) -> dict[tuple[int, int], TableCell]:
    return {(cell.row, cell.column): cell for cell in table.cells}


def test_typed_numbers() -> None:
    assert typed("42") == (42, "number")
    assert typed("-3.5") == (-3.5, "number")
    assert typed("0.1") == (0.1, "number")
    assert typed("12.50") == ("12.50", "text")
    assert typed("1,000") == ("1,000", "text")
    assert typed("1e3") == ("1e3", "text")
    assert typed("+7") == ("+7", "text")
    assert typed("007") == ("007", "text")
    assert typed("9007199254740993") == ("9007199254740993", "text")
    assert typed("Rhine") == ("Rhine", "text")
    assert typed("  ") == (None, "blank")
    assert typed("") == (None, "blank")


def test_csv_table_has_a_header_row() -> None:
    builder = built("csv")
    extract_delimited("river,flow\nRhine,2300\nElbe,870\n", builder, ",")
    found = document(builder)
    (table,) = found.tables
    assert table.records is True
    assert (table.rows, table.columns, table.block) == (3, 2, 1)
    assert table.cells == ()
    assert table.uncertain_rows == ()


def test_a_csv_cell_holding_a_tab_makes_its_row_uncertain() -> None:
    builder = built("csv")
    extract_delimited('a,b\n"x\ty",z\nplain,row\n', builder, ",")
    (table,) = document(builder).tables
    assert table.uncertain_rows == (2,)


def test_markdown_table_header_and_alignment_ignored() -> None:
    builder = built("markdown")
    extract_markdown("# T\n\n| River | Flow |\n|:--|--:|\n| Rhine | 2300 |\n| Elbe | |\n", builder, 64)
    found = document(builder)
    (table,) = found.tables
    cells = grid(table)
    assert (table.rows, table.columns) == (3, 2)
    assert found.blocks[table.block - 1].kind == "table_row"
    assert cells[(1, 1)].text == "River"
    assert cells[(1, 1)].header
    assert cells[(2, 2)].text == "2300"
    assert not cells[(2, 2)].header
    assert cells[(3, 2)].text == ""
    assert not any(cell.uncertain for cell in table.cells)


ARTICLE = (
    "<html><body><article><h1>Rivers</h1>"
    "<p>An introduction long enough for the extractor to keep this article's main content.</p>"
    "{table}"
    "<p>A closing paragraph, long enough that the article clearly counts as content.</p>"
    "</article></body></html>"
)


def html_tables(table: str) -> tuple[Document, tuple[DocTable, ...]]:
    builder = built("html")
    extract_html(ARTICLE.format(table=table).encode(), builder)
    found = document(builder)
    return found, found.tables


def test_html_table_with_th_marks_headers() -> None:
    found, (table,) = html_tables(
        "<table><caption>Flows</caption><tr><th>River</th><th>Flow</th></tr>"
        "<tr><td>Rhine</td><td>2300</td></tr></table>"
    )
    cells = grid(table)
    assert table.title == "Flows"
    assert (table.rows, table.columns) == (2, 2)
    assert cells[(1, 1)].header
    assert cells[(1, 2)].header
    assert cells[(2, 1)].text == "Rhine"
    assert not cells[(2, 1)].header
    assert found.blocks[table.block - 1].kind == "table_row"
    assert not any(cell.uncertain for cell in table.cells)


def test_spans_never_shift_cells_silently() -> None:
    _, (table,) = html_tables(
        "<table><thead><tr><th>River</th><th colspan='2'>Flow</th></tr></thead>"
        "<tbody><tr><td rowspan='2'>Rhine</td><td>1</td><td>2</td></tr>"
        "<tr><td>3</td><td>4</td></tr></tbody></table>"
    )
    cells = grid(table)
    assert (table.rows, table.columns) == (3, 3)
    assert cells[(1, 2)].text == "Flow"
    assert cells[(1, 2)].column_span == 2
    assert (1, 3) not in cells
    assert cells[(2, 1)].text == "Rhine"
    assert cells[(2, 1)].row_span == 2
    assert (3, 1) not in cells
    assert cells[(3, 2)].text == "3"
    assert cells[(3, 3)].text == "4"
    assert not any(cell.uncertain for cell in table.cells)


def test_a_table_not_found_in_the_original_is_uncertain() -> None:
    builder = built("html")
    builder.add("table_row", "a\tb")
    builder.add("table_row", "c")
    # Trafilatura's table, with no counterpart in the original: every cell is marked, none is trusted.
    builder.table_from_rows(1, None, [["a", "b"], ["c", ""]])
    (table,) = document(builder).tables
    assert all(cell.uncertain for cell in table.cells)


def test_cell_count_is_bounded_by_max_items() -> None:
    rows = "".join(f"<tr><td>{row}</td>" + "<td>x</td>" * 99 + "</tr>" for row in range(100))
    builder = built("html", max_items=500)
    extract_html(ARTICLE.format(table=f"<table>{rows}</table>").encode(), builder)
    found = document(builder)
    (table,) = found.tables
    assert len(table.cells) <= 500
    assert table.complete is False
    assert found.listing_truncated is True


def table_reply(**cell: object) -> bytes:
    import json

    value = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": "html",
        "metadata": {},
        "blocks": [{"kind": "table_row", "text": "a"}],
        "links": [],
        "nodes": [],
        "columns": [],
        "tables": [
            {
                "block": 1,
                "rows": 1,
                "columns": 1,
                "complete": True,
                "records": False,
                "uncertain_rows": [],
                "cells": [
                    {
                        "row": 1,
                        "column": 1,
                        "text": "a",
                        "header": False,
                        "row_span": 1,
                        "column_span": 1,
                        "uncertain": False,
                        **cell,
                    }
                ],
            }
        ],
        "truncated": False,
        "listing_truncated": False,
    }
    return json.dumps(value).encode()


def test_table_reply_shape_is_checked() -> None:
    assert isinstance(parse_reply(table_reply(), max_items=10), Document)
    for bad in ({"row": 2}, {"column": 0}, {"column_span": 2}, {"row_span": 0}):
        with pytest.raises(ProtocolViolation):
            parse_reply(table_reply(**bad), max_items=10)


def test_tables_round_trip_through_storage() -> None:
    builder = built("markdown")
    extract_markdown("| a | b |\n|---|---|\n| 1 | 2 |\n", builder, 64)
    found = document(builder)
    again = parse_reply(document_bytes(found), max_items=1000)
    assert again == found


def test_a_table_cannot_carry_deep_nesting_outside_its_cells() -> None:
    import json

    value = json.loads(table_reply())
    value["metadata"] = {"title": [[["deep"]]]}
    with pytest.raises(ProtocolViolation):
        parse_reply(json.dumps(value).encode(), max_items=10)


def test_a_caption_row_from_the_extractor_becomes_the_title() -> None:
    found, (table,) = html_tables(
        "<table><caption>Flows</caption><tr><td>Rhine</td><td>2300</td></tr><tr><td>Elbe</td><td>870</td></tr></table>"
    )
    assert table.title == "Flows"
    assert table.rows == 2
    assert found.blocks[table.block - 1].text == "Rhine\t2300"


def test_overlapping_spans_are_uncertain() -> None:
    # D's three columns cross the slot B's rowspan holds: the table model places it, but not cleanly.
    _, (table,) = html_tables(
        "<table><tr><td>A</td><td rowspan='2'>B</td><td>C</td></tr><tr><td colspan='3'>D</td><td>E</td></tr></table>"
    )
    cells = grid(table)
    assert not any(cell.uncertain for (row, _), cell in cells.items() if row == 1)
    assert all(cell.uncertain for (row, _), cell in cells.items() if row == 2)


def test_a_records_row_cut_at_the_block_bound_is_uncertain() -> None:
    from grenslan.extraction.protocol import MAX_BLOCK_CHARS
    from grenslan.extraction.provider import PROCESSING
    from grenslan.extraction.replies import Block
    from grenslan.extraction.representation import Representation
    from grenslan.extraction.tables import tables_of

    long_row = "x\t" + "y" * MAX_BLOCK_CHARS
    cut = long_row[:MAX_BLOCK_CHARS]
    parsed = Document(
        "csv",
        {},
        (Block("header", "a\tb"), Block("record", cut, record=1), Block("record", "1\t2", record=2)),
        (),
        (),
        ("a", "b"),
        True,
        tables=(DocTable(1, 3, 2, records=True),),
    )
    representation = Representation.of(parsed)
    result, _ = tables_of(representation, representation.select(None), PROCESSING, 100)
    rows = {cell.row: cell.uncertain for cell in result.tables[0].cells}
    assert rows == {1: False, 2: True, 3: False}
