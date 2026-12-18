"""Text already held for an artifact, found without asking any processor, and the span a locator names in it
(TC-038, TC-055, AD-392)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_B, Harness, make_harness
from document_support import call as document_call
from image_support import image_original
from inspect_support import Worker, inspection, invocation_for, original
from inspect_support import call as web_call
from office_support import office_setup
from pdf_support import PdfWorker
from test_document_office import workbook
from test_document_pdf import setup as pdf_setup
from test_image_ocr import animated, handler_with

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.extraction import families
from grenslan.extraction.replies import Block, Document
from grenslan.extraction.representation import SEPARATOR, Representation
from grenslan.service.locating import EXCERPT_CHARS, HeldText, excerpt_of, span_of
from grenslan.service.web_inspect import WebFindHandler

pytestmark = pytest.mark.gate("A-G04")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def held_of(document: Document) -> HeldText:
    return HeldText(artifact={}, capture={}, representation=Representation.of(document), frame_blocks=None)


def doc(format: str, *blocks: Block) -> Document:
    return Document(format, {}, blocks, (), (), (), False)


async def test_held_whole_document_by_original_and_by_text_artifact(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = Worker()
    monkeypatch.setattr(families, "run_extraction", worker)
    core = await inspection(harness)
    uri = await original(harness)
    found = await web_call(WebFindHandler(core), "web_find", resource_uri=uri, query="downhill")
    assert found.status.value == "completed", found.issues
    locator = found.result["matches"][0]["locator"]
    derivations = core._derivations
    original_id = uri.rsplit("/", 1)[1]
    by_original = await derivations.held(invocation_for(), original_id, locator)
    assert isinstance(by_original, HeldText)
    assert by_original.artifact["representation"] == "text"
    assert by_original.capture["capture_id"] == found.result["capture"]["capture_id"]
    by_text = await derivations.held(invocation_for(), by_original.artifact["artifact_id"], locator)
    assert isinstance(by_text, HeldText)
    assert by_text.artifact["artifact_id"] == by_original.artifact["artifact_id"]
    span = span_of(by_text, locator)
    assert span is not None
    assert excerpt_of(by_text, span) == "downhill"


async def test_held_answers_other_owners_as_unknown(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(families, "run_extraction", Worker())
    core = await inspection(harness)
    uri = await original(harness)
    await web_call(WebFindHandler(core), "web_find", resource_uri=uri, query="downhill")
    foreign = await core._derivations.held(invocation_for(APP_B), uri.rsplit("/", 1)[1], {"type": "whole"})
    unknown = await core._derivations.held(invocation_for(APP_B), "art_unknown", {"type": "whole"})
    assert isinstance(foreign, Issue)
    assert foreign == unknown


async def test_held_pdf_page_by_page_locator(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(5)
    tools, uri = await pdf_setup(harness, monkeypatch, worker)
    found = await document_call(tools.find, "document_find", artifact_uri=uri, query="Body", selection={"pages": [2]})
    assert found.status.value == "completed", found.issues
    locator = found.result["matches"][0]["locator"]
    assert locator["page"] == 2
    derivations = tools.read._derivations
    original_id = uri.rsplit("/", 1)[1]
    held = await derivations.held(invocation_for(tool="document_find"), original_id, locator)
    assert isinstance(held, HeldText)
    names = {item["name"]: item["value"] for item in held.artifact["processing"]["material_configuration"]}
    assert names["page"] == 2
    assert held.artifact["representation"] == "text"
    never = await derivations.held(invocation_for(tool="document_find"), original_id, {"type": "page", "page": 3})
    assert isinstance(never, Issue)
    assert never.code is IssueCode.ARTIFACT_UNAVAILABLE
    assert span_of(held, locator) is not None
    assert span_of(held, {**locator, "page": 99}) is None
    whole = await derivations.held(invocation_for(tool="document_find"), original_id, {"type": "whole"})
    assert isinstance(whole, Issue)


async def test_held_never_calls_a_provider(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(5)
    tools, uri = await pdf_setup(harness, monkeypatch, worker)
    original_id = uri.rsplit("/", 1)[1]
    derivations = tools.read._derivations
    before = len(worker.calls)
    answer = await derivations.held(invocation_for(tool="document_find"), original_id, {"type": "page", "page": 1})
    assert isinstance(answer, Issue)
    assert answer.code is IssueCode.ARTIFACT_UNAVAILABLE
    await document_call(tools.find, "document_find", artifact_uri=uri, query="Body", selection={"pages": [1]})
    during = len(worker.calls)
    held = await derivations.held(invocation_for(tool="document_find"), original_id, {"type": "page", "page": 1})
    assert isinstance(held, HeldText)
    assert len(worker.calls) == during > before


def test_span_of_paragraph_range_and_whole() -> None:
    held = held_of(doc("html", Block("paragraph", "Alpha beta"), Block("paragraph", "Gamma delta")))
    text = held.representation.text
    assert span_of(held, {"type": "paragraph", "paragraph": 2}) == (len("Alpha beta") + len(SEPARATOR), len(text))
    assert span_of(held, {"type": "offset", "character_range": {"start": 6, "end": 10}}) == (6, 10)
    second = {"type": "paragraph", "paragraph": 2, "character_range": {"start": 12, "end": 17}}
    assert span_of(held, second) == (12, 17)
    assert span_of(held, {"type": "whole"}) == (0, len(text))
    assert span_of(held, {"type": "offset", "character_range": {"start": 6, "end": 999}}) is None
    assert span_of(held, {"type": "offset", "character_range": {"start": 6, "end": 6}}) is None
    assert span_of(held, {"type": "paragraph", "paragraph": 3}) is None


def test_span_of_sheet_slide_path_and_record() -> None:
    sheet = held_of(
        doc(
            "xlsx",
            Block("cell", "1", sheet="Data", cell="A1"),
            Block("cell", "2", sheet="Data", cell="B1"),
            Block("cell", "3", sheet="Data", cell="A2"),
        )
    )
    start, end = span_of(sheet, {"type": "sheet", "sheet": "Data", "cells": "A1:B1"}) or (0, 0)
    assert sheet.representation.text[start:end] == "1" + SEPARATOR + "2"
    assert span_of(sheet, {"type": "sheet", "sheet": "Data", "cells": "C9"}) is None
    slides = held_of(doc("pptx", Block("paragraph", "First", slide=1), Block("paragraph", "Second", slide=2)))
    start, end = span_of(slides, {"type": "slide", "slide": 2}) or (0, 0)
    assert slides.representation.text[start:end] == "Second"
    tree = held_of(doc("json", Block("value", "x", path="/a"), Block("value", "y", path="/b")))
    start, end = span_of(tree, {"type": "path", "path": "/b"}) or (0, 0)
    assert tree.representation.text[start:end] == "y"
    rows = held_of(doc("csv", Block("record", "r1", record=1), Block("record", "r2", record=2)))
    start, end = span_of(rows, {"type": "record", "record": 2}) or (0, 0)
    assert rows.representation.text[start:end] == "r2"


def test_excerpt_is_bounded() -> None:
    held = held_of(doc("html", Block("paragraph", "x" * (EXCERPT_CHARS + 50))))
    assert excerpt_of(held, (0, EXCERPT_CHARS + 50)) == "x" * EXCERPT_CHARS


async def test_held_ocr_frame_and_span(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, handler_worker = await handler_with(harness, monkeypatch)
    uri = await image_original(harness, animated(2), "image/gif")
    recognized = await document_call(handler, "image_ocr", artifact_uri=uri)
    assert recognized.status.value == "completed", recognized.issues
    assert handler_worker.calls
    locator: dict[str, Any] = {"type": "frame", "frame": 2, "paragraph": 1, "character_range": {"start": 0, "end": 3}}
    held = await handler._derivations.held(invocation_for(tool="image_ocr"), uri.rsplit("/", 1)[1], locator)
    assert isinstance(held, HeldText), held
    assert held.artifact["representation"] == "structured"
    assert held.frame_blocks is not None
    assert held.frame_blocks[0].text == "frame 2"
    assert held.representation.certainty(0)[0] is True
    span = span_of(held, locator)
    assert span is not None
    assert excerpt_of(held, span) == "fra"


async def test_held_workbook_whole_never_reads_a_sheet(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, uri, _ = await office_setup(harness, monkeypatch, "xlsx", workbook("Data", "Notes"))
    found = await document_call(tools.find, "document_find", artifact_uri=uri, query="Notes text")
    assert found.status.value == "completed", found.issues
    original_id = uri.rsplit("/", 1)[1]
    derivations = tools.derivations
    sheet = await derivations.held(
        invocation_for(tool="document_find"), original_id, {"type": "sheet", "sheet": "Notes"}
    )
    assert isinstance(sheet, HeldText)
    assert span_of(sheet, {"type": "sheet", "sheet": "Data"}) is None
    whole = await derivations.held(invocation_for(tool="document_find"), original_id, {"type": "whole"})
    assert isinstance(whole, Issue)
