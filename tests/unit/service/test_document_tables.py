"""``document_tables``: tables as typed cells with A1 locators, bounded and continued by cell (TC-029)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from document_support import Detector, call, core, providers, upload
from inspect_support import Worker, original

from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Block, Detected, DocTable, Document, TableCell
from grenslan.service.document_tools import DocumentTablesHandler
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

pytestmark = pytest.mark.gate("D-G05")


def cells(*rows: tuple[str, ...], header_rows: int = 1) -> tuple[TableCell, ...]:
    return tuple(
        TableCell(row, column, text, header=row <= header_rows)
        for row, values in enumerate(rows, 1)
        for column, text in enumerate(values, 1)
    )


def html(format: str = "html") -> Document:
    return Document(
        format,
        {},
        (
            Block("heading", "Prices", level=2),
            Block("paragraph", "item | cost"),
            Block("paragraph", "tea | 1.50"),
            Block("paragraph", "cake | 3"),
            Block("heading", "Sizes", level=2),
            Block("paragraph", "small | 1"),
        ),
        (),
        (),
        (),
        False,
        tables=(
            DocTable(2, 3, 2, cells(("item", "cost"), ("tea", "1.50"), ("cake", "3")), title="Prices"),
            DocTable(6, 1, 2, cells(("small", "1"), header_rows=0)),
        ),
    )


def records(format: str = "csv") -> Document:
    rows = ("year\tcount", "2024\t007", "2025\t-0.5", "2026\t9007199254740993", "2027\t1e3", "2028\t12")
    return Document(
        format,
        {},
        (Block("header", rows[0]), *(Block("record", row, record=number) for number, row in enumerate(rows[1:], 1))),
        (),
        (),
        ("year", "count"),
        False,
        tables=(DocTable(1, len(rows), 2, records=True),),
    )


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker(html())

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(native_text, "run_extraction", fake)
    return fake


async def handler(h: Harness, detector: Detector | None = None) -> DocumentTablesHandler:
    providing = await providers()
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(), detect=detector or Detector())
    return DocumentTablesHandler(core(h, providing, derivations), derivations, uploads)


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


def values(table: dict[str, Any]) -> list[tuple[str, Any, str]]:
    return [(cell["locator"]["cells"], cell.get("value"), cell["value_type"]) for cell in table["cells"]]


async def test_tables_wire_matches_the_schema(harness: Harness, worker: Worker) -> None:
    tables = await handler(harness)
    for document, media_type in (
        (html(), "text/html"),
        (html("xhtml"), "application/xhtml+xml"),
        (html("markdown"), "text/markdown"),
        (records(), "text/csv"),
        (records("tsv"), "text/tab-separated-values"),
    ):
        worker.document = document
        uri = await original(harness, b"x", media_type=media_type)
        outcome = await call(tables, "document_tables", artifact_uri=uri)
        assert outcome.status.value == "completed", document.format
        result = outcome.result
        assert result["coverage"]["complete"] is True
        first = result["tables"][0]
        assert first["processing"]["provider"] == "text"
        assert first["locator"]["type"] in ("paragraph", "record")
        assert "character_range" not in first["locator"]
        assert first["cells"][0]["locator"]["cells"] == "A1"
        assert first["cells"][0]["header"] is True
    worker.document = html()
    prices = await original(harness, b"x")
    table = (await call(tables, "document_tables", artifact_uri=prices)).result["tables"][0]
    assert table["title"] == "Prices"
    assert (table["row_count"], table["column_count"]) == (3, 2)
    assert values(table)[2:4] == [("A2", "tea", "text"), ("B2", "1.50", "text")]


async def test_number_cells_are_json_numbers_only_when_exact(harness: Harness, worker: Worker) -> None:
    worker.document = records()
    uri = await upload(harness, b"x", label="counts.csv", media_type="text/csv")
    outcome = await call(await handler(harness), "document_tables", artifact_uri=uri)
    (table,) = outcome.result["tables"]
    assert values(table) == [
        ("A1", "year", "text"),
        ("B1", "count", "text"),
        ("A2", 2024, "number"),
        ("B2", "007", "text"),
        ("A3", 2025, "number"),
        ("B3", -0.5, "number"),
        ("A4", 2026, "number"),
        ("B4", "9007199254740993", "text"),
        ("A5", 2027, "number"),
        ("B5", "1e3", "text"),
        ("A6", 2028, "number"),
        ("B6", 12, "number"),
    ]
    assert [cell["locator"]["record"] for cell in table["cells"][2:4]] == [1, 1]


async def test_cells_past_max_items_continue(harness: Harness, worker: Worker) -> None:
    tables = await handler(harness)
    uri = await original(harness, b"x")
    first = await call(tables, "document_tables", artifact_uri=uri, max_items=4)
    assert [len(table["cells"]) for table in first.result["tables"]] == [4]
    assert first.result["coverage"]["complete"] is False
    assert first.result["coverage"]["omitted"] == []
    assert first.result["omitted"] is True
    token = first.result["continuation"]
    rest = await call(tables, "document_tables", artifact_uri=uri, max_items=4, continuation=token)
    assert [values(table)[0][0] for table in rest.result["tables"]] == ["A3", "A1"]
    assert [len(table["cells"]) for table in rest.result["tables"]] == [2, 2]
    assert rest.result["coverage"]["complete"] is True
    assert "continuation" not in rest.result
    refused = await call(tables, "document_tables", artifact_uri=uri, max_items=3, continuation=token)
    assert codes(refused) == ["invalid_request"]


async def test_tables_selection_by_section_and_records(harness: Harness, worker: Worker) -> None:
    tables = await handler(harness)
    uri = await original(harness, b"x")
    sizes = await call(tables, "document_tables", artifact_uri=uri, selection={"heading": "Sizes"})
    assert [table.get("title") for table in sizes.result["tables"]] == [None]
    assert values(sizes.result["tables"][0])[0] == ("A1", "small", "text")
    nothing = await call(tables, "document_tables", artifact_uri=uri, selection={"heading": "Absent"})
    assert nothing.result["tables"] == []
    assert nothing.result["coverage"]["inspected"] == []
    worker.document = records()
    csv = await original(harness, b"y", media_type="text/csv")
    picked = await call(tables, "document_tables", artifact_uri=csv, selection={"records": {"start": 2, "end": 3}})
    assert [cell[0] for cell in values(picked.result["tables"][0])] == ["A1", "B1", "A3", "B3"]
    refused = await call(tables, "document_tables", artifact_uri=csv, selection={"pages": [1]})
    assert codes(refused) == ["invalid_request"]


async def test_tables_unsupported_for_json_xml_text_and_binary(harness: Harness, worker: Worker) -> None:
    tables = await handler(harness)
    for format, media_type in (("json", "application/json"), ("xml", "application/xml"), ("text", "text/plain")):
        worker.document = Document(format, {}, (Block("paragraph", "x"),), (), (), (), False)
        uri = await original(harness, b"x", media_type=media_type)
        assert codes(await call(tables, "document_tables", artifact_uri=uri)) == ["unsupported_capability"], format
    calls = len(worker.calls)
    pdf = await upload(harness, b"%PDF-1.7", media_type="application/pdf")
    binary = await handler(harness, Detector(Detected("pdf")))
    assert codes(await call(binary, "document_tables", artifact_uri=pdf)) == ["unsupported_capability"]
    assert codes(await call(tables, "document_tables", artifact_uri=pdf, method="layout")) == ["unsupported_capability"]
    assert len(worker.calls) == calls


async def test_an_incomplete_table_is_reported_for_a_records_selection(harness: Harness, worker: Worker) -> None:
    whole = records()
    worker.document = Document(
        "csv", {}, whole.blocks, (), (), whole.columns, False, tables=(DocTable(1, 6, 2, records=True, complete=False),)
    )
    csv = await original(harness, b"y", media_type="text/csv")
    picked = await call(
        await handler(harness), "document_tables", artifact_uri=csv, selection={"records": {"start": 2, "end": 3}}
    )
    assert "resource_limit" in codes(picked)
