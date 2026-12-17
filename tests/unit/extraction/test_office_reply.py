"""Office content in the worker protocol: cell blocks, sheet tables and the locator fields of slides and parts."""

from __future__ import annotations

import json

import pytest

from grenslan.extraction.document import DocumentBuilder
from grenslan.extraction.protocol import MAX_BLOCKS, PROTOCOL_VERSION, ProtocolViolation
from grenslan.extraction.replies import Block, DocTable, Document, document_bytes, parse_reply


def _reply(value: dict[str, object]) -> bytes:
    return json.dumps(value).encode()


def _ok(blocks: list[dict[str, object]], tables: list[dict[str, object]] | None = None, format: str = "xlsx") -> bytes:
    return _reply({
        "protocol": PROTOCOL_VERSION, "status": "ok", "format": format, "metadata": {}, "blocks": blocks,
        "links": [], "nodes": [], "columns": [], "tables": tables or [], "truncated": False,
        "listing_truncated": False,
    })  # fmt: skip


def test_protocol_version_is_eight() -> None:
    assert PROTOCOL_VERSION == 8


def test_a_cell_block_round_trips_with_its_formula_and_stored_state() -> None:
    builder = DocumentBuilder("xlsx", output_bytes=1 << 20, max_items=100)
    assert builder.cell_block("Sales", "B2", "", value_type=None, formula="=A1*2", cached=False)
    document = parse_reply(json.dumps(builder.reply()).encode(), max_items=100)
    assert isinstance(document, Document)
    (block,) = document.blocks
    assert (block.kind, block.text, block.sheet, block.cell) == ("cell", "", "Sales", "B2")
    assert (block.formula, block.cached, block.value_type) == ("=A1*2", False, None)


def test_a_cell_block_without_a_sheet_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(_ok([{"kind": "cell", "text": "1", "cell": "A1", "cached": True}]), max_items=100)


def test_a_cell_field_on_another_kind_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(_ok([{"kind": "paragraph", "text": "1", "formula": "=1"}]), max_items=100)


def test_a_malformed_cell_reference_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(_ok([{"kind": "cell", "text": "1", "sheet": "S", "cell": "a1", "cached": True}]), max_items=100)


def test_a_sheet_table_lists_no_cells() -> None:
    cell = {"row": 1, "column": 1, "text": "1", "header": False, "row_span": 1, "column_span": 1, "uncertain": False}
    table = {
        "block": 1, "rows": 1, "columns": 1, "complete": True, "records": False, "uncertain_rows": [],
        "cells": [cell], "sheet": True, "origin": [1, 1], "merges": [],
    }  # fmt: skip
    block = {"kind": "cell", "text": "1", "sheet": "S", "cell": "A1", "cached": True, "value_type": "number"}
    with pytest.raises(ProtocolViolation):
        parse_reply(_ok([block], [table]), max_items=100)


def test_an_office_document_reply_names_its_format() -> None:
    document = parse_reply(_ok([{"kind": "paragraph", "text": "x"}], format="docx"), max_items=100)
    assert isinstance(document, Document)
    assert document.format == "docx"


def test_document_bytes_keeps_office_fields() -> None:
    builder = DocumentBuilder("pptx", output_bytes=1 << 20, max_items=100)
    builder.add("heading", "Plan", level=1, slide=1, shape="Title 1 #2")
    builder.add("paragraph", "Secret", slide=2, shape="Box #3", hidden=True)
    sheet = DocumentBuilder("xlsx", output_bytes=1 << 20, max_items=100)
    sheet.cell_block("Sales", "B2", "5.5", value_type="number", formula="=SUM(B1:B1)", cached=True)
    sheet.sheet_table(1, "Sales", (2, 2), 1, 1, ["B2:C3"])
    words = DocumentBuilder("docx", output_bytes=1 << 20, max_items=100)
    words.add("paragraph", "Page 1", part="footer")
    for built in (builder, sheet, words):
        parsed = parse_reply(json.dumps(built.reply()).encode(), max_items=100)
        assert isinstance(parsed, Document)
        assert parse_reply(document_bytes(parsed), max_items=MAX_BLOCKS) == parsed
    parsed = parse_reply(json.dumps(sheet.reply()).encode(), max_items=100)
    assert isinstance(parsed, Document)
    assert parsed.tables == (DocTable(1, 1, 1, title="Sales", sheet=True, origin=(2, 2), merges=("B2:C3",)),)
    hidden = parse_reply(json.dumps(builder.reply()).encode(), max_items=100)
    assert isinstance(hidden, Document)
    assert hidden.blocks[1] == Block("paragraph", "Secret", slide=2, object="Box #3", hidden=True)


def test_merges_past_the_item_limit_are_cut_and_flagged() -> None:
    builder = DocumentBuilder("xlsx", output_bytes=1 << 20, max_items=2)
    builder.cell_block("S", "A1", "1", value_type="number", formula=None, cached=True)
    builder.sheet_table(1, "S", (1, 1), 1, 1, ["A1:B2", "C1:D2", "E1:F2"])
    reply = builder.reply()
    assert reply["tables"][0]["merges"] == ["A1:B2", "C1:D2"]  # type: ignore[index]
    assert reply["listing_truncated"] is True
