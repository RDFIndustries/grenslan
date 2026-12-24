"""The ``document_*`` tools over DOCX, XLSX and PPTX, read by the ``office`` processor (T-408, T-409, T-410)."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from artifact_support import APP_A, Harness, make_harness
from binary_fixtures import docx_rich, patch_zip, pptx_rich, xlsx_rich, xlsx_wide
from document_support import call
from office_support import office_setup

from grenslan.service.document_sheets import SHEETS_PER_CALL


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


def texts(outcome: Any) -> list[str]:
    return [item["text"] for item in outcome.result["content"]]


def workbook(*names: str, hidden: tuple[str, ...] = ()) -> bytes:
    book = openpyxl.Workbook()
    book.active.title = names[0]
    for name in names[1:]:
        book.create_sheet(name)
    for name in names:
        book[name]["A1"] = f"{name} text"
        book[name].sheet_state = "hidden" if name in hidden else "visible"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def all_hidden() -> bytes:
    return patch_zip(
        xlsx_rich(),
        {"xl/workbook.xml": lambda data: data.replace(b'sheetId="1" state="visible"', b'sheetId="1" state="hidden"')},
        {},
    )


def renamed(data: bytes, old: str, new: str) -> bytes:
    """``data`` with a sheet renamed in the workbook part alone, as only a crafted file would hold it."""
    return patch_zip(
        data, {"xl/workbook.xml": lambda part: part.replace(f'name="{old}"'.encode(), f'name="{new}"'.encode())}, {}
    )


async def test_docx_reads_with_sections_and_part_locators(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "docx", docx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    content = outcome.result["content"]
    grow = next(item for item in content if item["text"] == "Grow steadily.")
    assert (grow["locator"]["section"], grow["locator"]["heading"]) == ("2", "Goals")
    header = next(item for item in content if item["text"] == "Company header")
    assert header["locator"]["section"] == "header"
    assert "tracked changes" in outcome.result["coverage"]["description"]
    notes = await call(t.read, "document_read", artifact_uri=uri, selection={"section": "footnote"})
    assert texts(notes) == ["A footnote."]


async def test_docx_find_and_tables(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "docx", docx_rich())
    found = await call(t.find, "document_find", artifact_uri=uri, query="Right")
    (match,) = found.result["matches"]
    assert match["locator"]["paragraph"] == 9
    tables = await call(t.tables, "document_tables", artifact_uri=uri)
    assert tables.status.value == "completed", tables.issues
    assert len(tables.result["tables"]) == 2
    assert tables.result["tables"][0]["cells"][0]["column_span"] == 2


async def test_docx_refuses_a_sheet_selector(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "docx", docx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "Sales"})
    assert codes(outcome) == ["invalid_request"]


async def test_pptx_skips_hidden_slides_unless_named(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "pptx", pptx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri)
    assert "Secret" not in texts(outcome)
    assert "Hidden slide 2 is not read" in outcome.result["coverage"]["description"]
    named = await call(t.read, "document_read", artifact_uri=uri, selection={"slides": [2]})
    assert texts(named) == ["Secret"]


async def test_pptx_find_locates_slide_and_object(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "pptx", pptx_rich())
    found = await call(t.find, "document_find", artifact_uri=uri, query="point")
    locators = [match["locator"] for match in found.result["matches"]]
    assert [(item["type"], item["slide"], item["object"]) for item in locators] == [("slide", 1, "Body #3")] * 2


async def test_xlsx_read_walks_visible_sheets_and_names_hidden_ones(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri, worker = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    assert texts(outcome)[:2] == ["Item", "Amount"]
    assert outcome.result["content"][0]["locator"] == {
        "type": "sheet",
        "sheet": "Sales",
        "cells": "A1",
        "paragraph": 1,
        "character_range": {"start": 0, "end": 4},
    }
    coverage = outcome.result["coverage"]
    assert coverage["inspected"] == [{"type": "sheet", "sheet": "Sales"}]
    assert "Hidden sheet 'Hidden' is not read" in coverage["description"]
    assert "Hidden rows 9 and columns D of sheet Sales are not read." in coverage["description"]
    assert [call.get("fields") for call in worker.parsed()] == [{"sheet": "Sales"}]


async def test_xlsx_sheet_matches_case_insensitively_when_unique(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "hidden"})
    assert texts(outcome) == ["behind"]
    assert "Sheet Hidden is hidden." in outcome.result["coverage"]["description"]


async def test_xlsx_sheet_names_differing_only_in_case_need_the_exact_name(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", renamed(workbook("Data", "Other"), "Other", "DATA"))
    exact = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "DATA"})
    assert texts(exact) == ["Other text"]
    ambiguous = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "data"})
    assert codes(ambiguous) == ["invalid_request"]


async def test_xlsx_unknown_sheet_is_invalid(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "Nope"})
    assert codes(outcome) == ["invalid_request"]
    assert "Nope" in outcome.issues[0].message


async def test_xlsx_cells_need_a_sheet(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"cells": "A1"})
    assert codes(outcome) == ["invalid_request"]
    assert outcome.issues[0].message == "cells selects within one sheet: name it in selection.sheet"
    within = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "Sales", "cells": "A1:B2"})
    assert texts(within) == ["Item", "Amount", "Pens", "3"]


@pytest.mark.parametrize("selection", [{"pages": [1]}, {"slides": [1]}, {"section": "1"}, {"path": "/a"}])
async def test_xlsx_refuses_selectors_it_has_nothing_for(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, selection: dict[str, Any]
) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    assert codes(await call(t.read, "document_read", artifact_uri=uri, selection=selection)) == ["invalid_request"]


async def test_xlsx_tables_carry_formula_and_cached_value(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.tables, "document_tables", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    (table,) = outcome.result["tables"]
    cells = {cell["locator"]["cells"]: cell for cell in table["cells"]}
    assert (cells["B4"]["formula"], cells["B4"]["cached_value"], cells["B4"]["value"]) == ("=SUM(B2:B3)", 5.5, 5.5)
    assert cells["B5"]["formula"] == "=B4*2"
    assert "cached_value" not in cells["B5"]
    assert (cells["A7"]["row_span"], cells["A7"]["column_span"]) == (2, 2)
    assert table["locator"]["cells"] == "A1:C7"


async def test_xlsx_all_hidden_is_an_empty_completed_answer(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, worker = await office_setup(harness, monkeypatch, "xlsx", all_hidden())
    outcome = await call(t.read, "document_read", artifact_uri=uri)
    assert outcome.status.value == "completed"
    assert outcome.result["content"] == []
    assert "Hidden sheet 'Sales'" in outcome.result["coverage"]["description"]
    assert "Hidden sheet 'Hidden'" in outcome.result["coverage"]["description"]
    assert worker.parsed() == []


async def test_xlsx_continuation_crosses_sheets(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"S{number}" for number in range(1, SHEETS_PER_CALL + 2)]
    t, uri, worker = await office_setup(harness, monkeypatch, "xlsx", workbook(*names))
    first = await call(t.read, "document_read", artifact_uri=uri)
    assert texts(first) == [f"{name} text" for name in names[:SHEETS_PER_CALL]]
    assert first.result["coverage"]["omitted"] == [{"type": "sheet", "sheet": names[-1]}]
    rest = await call(t.read, "document_read", artifact_uri=uri, continuation=first.result["continuation"])
    assert texts(rest) == [f"{names[-1]} text"]
    assert "continuation" not in rest.result
    assert len(worker.parsed()) == len(names)


async def test_xlsx_continuation_resumes_inside_a_sheet(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    first = await call(t.read, "document_read", artifact_uri=uri, max_chars=6)
    assert texts(first) == ["Item", "Am"]
    rest = await call(t.read, "document_read", artifact_uri=uri, max_chars=6, continuation=first.result["continuation"])
    assert texts(rest)[0] == "ount"


async def test_xlsx_token_for_a_released_sheet_is_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    first = await call(t.read, "document_read", artifact_uri=uri, max_chars=6, representation="structured")
    structured = first.result["artifacts"][0]
    harness.store.release(APP_A, str(structured["artifact_id"]))
    refused = await call(
        t.read,
        "document_read",
        artifact_uri=uri,
        max_chars=6,
        representation="structured",
        continuation=first.result["continuation"],
    )
    assert codes(refused) == ["invalid_request"]


@pytest.mark.gate("A-G03")
async def test_xlsx_sheet_is_derived_once_and_reused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, worker = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    await call(t.read, "document_read", artifact_uri=uri)
    await call(t.find, "document_find", artifact_uri=uri, query="Pens")
    found = await call(t.tables, "document_tables", artifact_uri=uri)
    assert found.status.value == "completed"
    assert len(worker.parsed()) == 1


async def test_a_partial_sheet_is_reported_with_its_last_row(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_wide(400, 20), max_output_bytes=60_000)
    outcome = await call(t.read, "document_read", artifact_uri=uri, max_chars=10)
    assert outcome.status.value == "partial"
    assert "The sheet was read through row" in outcome.result["coverage"]["description"]
    assert "truncated" in codes(outcome) or outcome.result["coverage"]["complete"] is False


async def test_render_refuses_office_and_points_to_the_original(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "docx", docx_rich())
    outcome = await call(t.render, "document_render", artifact_uri=uri)
    assert codes(outcome) == ["unsupported_capability"]
    assert outcome.issues[0].message == (
        "no configured content processor renders docx content; read it, or deliver the original with "
        "document_read representation original"
    )


async def test_office_media_publishes_images_with_slide_locators(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf_support import checking

    from grenslan.service import recheck

    monkeypatch.setattr(recheck, "run_extraction", checking)
    t, uri, _ = await office_setup(harness, monkeypatch, "pptx", pptx_rich())
    outcome = await call(t.media, "document_media", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    (entry,) = outcome.result["media"]
    assert entry["locator"]["type"] == "slide"
    assert entry["locator"]["slide"] == 1
    assert entry["locator"]["object"].startswith("Picture ")
    assert entry["artifact"]["representation"] == "image"
    refused = await call(t.media, "document_media", artifact_uri=uri, selection={"sheet": "Sales"})
    assert codes(refused) == ["invalid_request"]


async def test_office_inspect_lists_sheets_with_their_state(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.inspect, "document_inspect", artifact_uri=uri)
    assert outcome.status.value == "completed", outcome.issues
    sheets = [node for node in outcome.result["structure"] if node["type"] == "sheet"]
    assert [(node["locator"]["sheet"], node["label"]) for node in sheets] == [
        ("Sales", "visible"),
        ("Hidden", "hidden"),
    ]
    capabilities = {entry["name"]: entry["status"] for entry in outcome.result["capabilities"]}
    assert capabilities["document_read"] == "enabled"
    assert capabilities["document_media"] == "enabled"
    assert capabilities["document_render"] == "unsupported"


async def test_pptx_tables_name_the_hidden_slides_they_skip(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "pptx", pptx_rich())
    tables = await call(t.tables, "document_tables", artifact_uri=uri)
    assert tables.status.value == "completed", tables.issues
    assert "Hidden slide 2 is not read" in tables.result["coverage"]["description"]


async def test_office_media_resolves_a_sheet_name_as_reading_does(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdf_support import checking

    from grenslan.service import recheck

    monkeypatch.setattr(recheck, "run_extraction", checking)
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.media, "document_media", artifact_uri=uri, selection={"sheet": "sales"})
    assert outcome.status.value == "completed", outcome.issues
    unknown = await call(t.media, "document_media", artifact_uri=uri, selection={"sheet": "Nope"})
    assert codes(unknown) == ["invalid_request"]


async def test_xlsx_sheets_the_listing_leaves_out_make_the_read_incomplete(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        body = workbook("Short", "x" * 300)
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", body)
    outcome = await call(t.read, "document_read", artifact_uri=uri)
    assert outcome.status.value in ("completed", "partial"), outcome.issues
    coverage = outcome.result["coverage"]
    assert coverage["complete"] is False
    assert "1 of the workbook's 2 sheets is not listed" in coverage["description"]


async def test_xlsx_unknown_sheet_message_names_the_sheet_count(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri, _ = await office_setup(harness, monkeypatch, "xlsx", xlsx_rich())
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"sheet": "Nope"})
    assert "the workbook's 2 sheets" in outcome.issues[0].message


@pytest.mark.gate("D-G07")
async def test_the_original_is_delivered_when_an_office_parse_fails(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = patch_zip(docx_rich(), {"word/document.xml": lambda data: data[: len(data) // 2]}, {})
    t, uri, _ = await office_setup(harness, monkeypatch, "docx", broken)
    failed = await call(t.read, "document_read", artifact_uri=uri)
    assert failed.status.value == "failed"
    assert codes(failed) == ["extraction_failed"]
    original = await call(t.read, "document_read", artifact_uri=uri, representation="original")
    assert original.status.value == "completed", original.issues
    assert [artifact["uri"] for artifact in original.result["artifacts"]] == [uri]
