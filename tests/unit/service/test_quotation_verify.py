"""``quotation_verify``: quotations checked against the stored representation of web pages, documents, PDF
pages, workbook sheets and recognized image frames (TC-041, TC-055, T-415)."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, Harness, make_harness
from document_support import Detector
from document_support import call as document_call
from document_support import uploads as uploads_for
from image_support import image_original
from inspect_support import Worker, inspection, invocation_for, original
from office_support import office_setup
from pdf_support import PdfWorker
from test_citation_get import CITER_A
from test_document_office import workbook
from test_document_pdf import setup as pdf_setup
from test_image_ocr import FrameWorker, animated, handler_with

from grenslan.extraction import families, ocr_provider
from grenslan.extraction.replies import Detected
from grenslan.extraction.representation import SEPARATOR
from grenslan.service import quotation_tool, quotations
from grenslan.service.citations import CitationIndex
from grenslan.service.documents import Inspection
from grenslan.service.quotation_tool import QuotationVerifyHandler

pytestmark = pytest.mark.gate("A-G04")

ARTICLE = (
    b"<html><body><h1>Intro</h1><p>Water runs downhill. Rivers carry it to the sea.</p>"
    b"<h2>Details</h2><p>Evaporation lifts water again.</p></body></html>"
)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


def citing(core: Inspection) -> None:
    core.citations = CitationIndex(core.store)
    core.cites = lambda context: "citation_get" in context.permissions


async def web_setup(h: Harness, monkeypatch: pytest.MonkeyPatch) -> tuple[QuotationVerifyHandler, str, Worker]:
    worker = Worker()
    monkeypatch.setattr(families, "run_extraction", worker)
    core = await inspection(h)
    citing(core)
    handler = QuotationVerifyHandler(core, core._derivations, uploads_for(h, Detector(Detected("html"))))
    return handler, await original(h, data=ARTICLE), worker


async def verify(handler: QuotationVerifyHandler, context: Any = CITER_A, **arguments: Any) -> Any:
    return await document_call(handler, "quotation_verify", context, **arguments)


async def test_exact_normalized_mismatch_on_html(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri, _ = await web_setup(harness, monkeypatch)
    exact = await verify(handler, artifact_uri=uri, quotation="runs downhill")
    assert exact.status.value == "completed", exact.issues
    assert exact.result["finding"] == "exact_match"
    assert exact.result["method"] == "literal"
    (match,) = exact.result["matches"]
    assert match["text"] == "runs downhill"
    assert match["citation"]["excerpt"] == "runs downhill"
    assert match["citation"]["locator"] == match["locator"]
    assert exact.result["artifact"]["artifact_id"] == match["citation"]["artifact_id"]
    assert exact.result["coverage"]["complete"] is True
    normalized = await verify(
        handler,
        artifact_uri=uri,
        quotation="Water  runs\ndownhill",
        match_mode="normalized",
        normalization=["whitespace"],
    )
    assert normalized.result["finding"] == "normalized_match"
    assert normalized.result["normalization"] == ["whitespace"]
    assert normalized.result["method"] == "literal; normalized: whitespace"
    assert normalized.result["matches"][0]["text"] == "Water runs downhill"
    mismatch = await verify(handler, artifact_uri=uri, quotation="runs uphill")
    assert mismatch.result["finding"] == "mismatch"
    assert mismatch.result["coverage"]["complete"] is True
    assert "matches" not in mismatch.result or mismatch.result["matches"] == []


async def test_quotation_across_paragraphs(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri, _ = await web_setup(harness, monkeypatch)
    answer = await verify(
        handler,
        artifact_uri=uri,
        quotation="to the sea. Details",
        match_mode="normalized",
        normalization=["whitespace"],
    )
    assert answer.result["finding"] == "normalized_match"
    (match,) = answer.result["matches"]
    assert match["text"] == "to the sea." + SEPARATOR + "Details"


async def test_selection_limits_the_scope(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri, _ = await web_setup(harness, monkeypatch)
    outside = await verify(handler, artifact_uri=uri, quotation="Rivers", selection={"heading": "Details"})
    assert outside.result["finding"] == "mismatch"
    inside = await verify(handler, artifact_uri=uri, quotation="Evaporation", selection={"heading": "Details"})
    assert inside.result["finding"] == "exact_match"
    assert inside.result["matches"][0]["locator"]["heading"] == "Details"


async def test_pdf_quotation_across_pages_has_two_cited_parts(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools, uri = await pdf_setup(harness, monkeypatch, PdfWorker(3))
    core = tools.find._core
    citing(core)
    handler = QuotationVerifyHandler(core, tools.find._derivations, tools.find._uploads)
    answer = await verify(handler, artifact_uri=uri, quotation="names Ohm Ω." + SEPARATOR + "Page 2")
    assert answer.status.value == "completed", answer.issues
    assert answer.result["finding"] == "exact_match"
    first, second = answer.result["matches"]
    assert first["locator"]["page"] == 1
    assert second["locator"]["page"] == 2
    assert first["citation"]["artifact_id"] != second["citation"]["artifact_id"]
    assert answer.result["method"] == "literal; spans artifacts"
    assert answer.result["coverage"]["inspected"] == [{"type": "page", "page": page} for page in (1, 2, 3)]
    absent = await verify(handler, artifact_uri=uri, quotation="Volt")
    assert absent.result["finding"] == "mismatch"


async def test_scanned_pdf_page_is_inconclusive(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    tools, uri = await pdf_setup(harness, monkeypatch, PdfWorker(2, kinds={1: "scanned"}), ocr=True)
    handler = QuotationVerifyHandler(tools.find._core, tools.find._derivations, tools.find._uploads)
    present = await verify(handler, artifact_uri=uri, quotation="Scanned text of page 1", selection={"pages": [1]})
    assert present.result["finding"] == "inconclusive"
    assert present.result["matches"][0]["uncertain"] is True
    absent = await verify(handler, artifact_uri=uri, quotation="Volt", selection={"pages": [1]})
    assert absent.result["finding"] == "inconclusive"


async def test_image_quotation_is_inconclusive_both_ways(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    ocr, _ = await handler_with(harness, monkeypatch)
    citing(ocr._core)
    handler = QuotationVerifyHandler(ocr._core, ocr._derivations, ocr._uploads, ocr)
    uri = await image_original(harness, animated(3), "image/gif")
    present = await verify(handler, artifact_uri=uri, quotation="frame 2")
    assert present.status.value == "completed", present.issues
    assert present.result["finding"] == "inconclusive"
    (match,) = present.result["matches"]
    assert match["locator"]["frame"] == 2
    assert match["uncertain"] is True
    assert match["citation"]["excerpt"] == "frame 2"
    assert present.result["coverage"]["inspected"] == [{"type": "frame", "frame": frame} for frame in (1, 2, 3)]
    absent = await verify(handler, artifact_uri=uri, quotation="frame 9")
    assert absent.result["finding"] == "inconclusive"
    refused = await verify(handler, artifact_uri=uri, quotation="frame", selection={"pages": [1]})
    assert [issue.code.value for issue in refused.issues] == ["invalid_request"]


async def test_xlsx_hidden_sheet_not_searched_unless_selected(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools, uri, _ = await office_setup(harness, monkeypatch, "xlsx", workbook("Data", "Secret", hidden=("Secret",)))
    handler = QuotationVerifyHandler(tools.find._core, tools.derivations, tools.find._uploads)
    unnamed = await verify(handler, artifact_uri=uri, quotation="Secret text")
    assert unnamed.result["finding"] == "mismatch"
    assert "Hidden sheet 'Secret' is not read" in unnamed.result["coverage"]["description"]
    named = await verify(handler, artifact_uri=uri, quotation="Secret text", selection={"sheet": "Secret"})
    assert named.result["finding"] == "exact_match"
    assert named.result["matches"][0]["locator"]["sheet"] == "Secret"


async def test_released_artifact_is_unavailable(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri, _ = await web_setup(harness, monkeypatch)
    harness.store.release(APP_A, uri.rsplit("/", 1)[1])
    answer = await verify(handler, artifact_uri=uri, quotation="runs downhill")
    assert answer.status.value == "partial"
    assert answer.result["finding"] == "unavailable"
    assert answer.result["coverage"]["complete"] is False
    assert [issue.code.value for issue in answer.issues] == ["not_found"]


async def test_wrong_context_quotation_verify(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri, worker = await web_setup(harness, monkeypatch)
    before = len(worker.calls)
    foreign = await verify(handler, APP_B, artifact_uri=uri, quotation="runs downhill")
    unknown = await verify(handler, APP_B, artifact_uri="grenslan://artifacts/art_neverissued", quotation="x")
    assert foreign.result == unknown.result
    assert foreign.issues == unknown.issues
    assert foreign.result["finding"] == "unavailable"
    assert [issue.code.value for issue in foreign.issues] == ["not_found"]
    assert len(worker.calls) == before


class SlowPdfWorker(PdfWorker):
    """A PDF worker that takes ``delay`` seconds to read each window of pages, and signals each read it starts."""

    def __init__(self, count: int, delay: float) -> None:
        super().__init__(count)
        self.delay = delay
        self.reading = asyncio.Event()

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
        if kwargs.get("operation", "parse") == "parse":
            self.reading.set()
            await asyncio.sleep(self.delay)
        return await super().__call__(media_type, format, body, **kwargs)


async def pdf_handler(
    h: Harness, monkeypatch: pytest.MonkeyPatch, worker: PdfWorker
) -> tuple[QuotationVerifyHandler, str]:
    tools, uri = await pdf_setup(h, monkeypatch, worker)
    return QuotationVerifyHandler(tools.find._core, tools.find._derivations, tools.find._uploads), uri


def page_numbers(locators: list[dict[str, Any]]) -> set[int]:
    return {int(locator["page"]) for locator in locators if locator.get("type") == "page"}


async def test_deadline_mid_document_is_inconclusive(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = SlowPdfWorker(20, delay=0.4)
    handler, uri = await pdf_handler(harness, monkeypatch, worker)
    arguments = {"artifact_uri": uri, "quotation": "Volt"}
    invocation = dataclasses.replace(
        invocation_for(CITER_A, "quotation_verify", **arguments), deadline=time.monotonic() + 0.6
    )
    outcome = await handler(invocation)
    result = outcome.result
    assert result is not None
    assert result["finding"] == "inconclusive"
    coverage = result["coverage"]
    assert coverage["complete"] is False
    assert page_numbers(coverage["inspected"]) == set(range(1, 9))
    assert set(range(9, 21)) <= page_numbers(coverage["omitted"])


async def test_every_selected_page_is_read_when_time_allows(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(20)
    handler, uri = await pdf_handler(harness, monkeypatch, worker)
    answer = await verify(handler, artifact_uri=uri, quotation="Body of page 19")
    assert answer.result["finding"] == "exact_match"
    assert answer.result["matches"][0]["locator"]["page"] == 19
    assert sorted(page for pages in worker.parsed_pages for page in pages) == list(range(1, 21))
    assert "continuation" not in answer.result
    absent = await verify(handler, artifact_uri=uri, quotation="Volt")
    assert absent.result["finding"] == "mismatch"
    assert page_numbers(absent.result["coverage"]["inspected"]) == set(range(1, 21))


async def test_cancellation_during_derivation_stops_work(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = SlowPdfWorker(20, delay=0.2)
    handler, uri = await pdf_handler(harness, monkeypatch, worker)
    task = asyncio.create_task(verify(handler, artifact_uri=uri, quotation="Volt"))
    while len(worker.parsed_pages) < 2:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.5)
    assert len(worker.parsed_pages) == 2


@pytest.mark.parametrize(
    ("quotation", "mode"),
    [
        ("Water runs downhill. Rivers carry it to the sea." + SEPARATOR, "exact"),
        (SEPARATOR + "Details", "exact"),
        ("Rivers carry it to the sea. ", "normalized"),
        (" Details", "normalized"),
    ],
)
async def test_quotation_at_a_block_boundary_reports_only_block_text(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, quotation: str, mode: str
) -> None:
    handler, uri, _ = await web_setup(harness, monkeypatch)
    extra: dict[str, Any] = (
        {"match_mode": "normalized", "normalization": ["whitespace"]} if mode == "normalized" else {}
    )
    answer = await verify(handler, artifact_uri=uri, quotation=quotation, **extra)
    assert answer.status.value == "completed", answer.issues
    (match,) = answer.result["matches"]
    assert match["text"] == quotation.strip()
    assert match["citation"]["excerpt"] == match["text"]


async def test_no_occurrence_across_pages_left_out(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await pdf_handler(harness, monkeypatch, PdfWorker(3))
    across = "names Ohm Ω." + SEPARATOR + "Page 3"
    skipped = await verify(handler, artifact_uri=uri, quotation=across, selection={"pages": [1, 3]})
    assert skipped.result["finding"] == "mismatch"
    adjacent = await verify(handler, artifact_uri=uri, quotation=across, selection={"pages": [2, 3]})
    assert adjacent.result["finding"] == "exact_match"


async def test_occurrences_past_the_bound_are_reported_cut(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri, _ = await web_setup(harness, monkeypatch)
    monkeypatch.setattr(quotation_tool, "occurrences", functools.partial(quotations.occurrences, limit=2))
    answer = await verify(handler, artifact_uri=uri, quotation="e")
    assert answer.status.value == "partial"
    assert len(answer.result["matches"]) == 2
    assert [issue.code.value for issue in answer.issues] == ["resource_limit"]


class RenamingWorker(FrameWorker):
    """Recognizes ``frame N`` in frame N, or ``word N`` once ``renamed`` is set."""

    renamed = False

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
        document = await super().__call__(media_type, format, body, **kwargs)
        if not self.renamed:
            return document
        blocks = tuple(
            dataclasses.replace(block, text=block.text.replace("frame", "word")) for block in document.blocks
        )
        return dataclasses.replace(document, blocks=blocks)


async def test_image_quotation_cites_the_default_reading_not_another(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ocr, _ = await handler_with(harness, monkeypatch)
    worker = RenamingWorker()
    monkeypatch.setattr(ocr_provider, "run_extraction", worker)
    citing(ocr._core)
    handler = QuotationVerifyHandler(ocr._core, ocr._derivations, ocr._uploads, ocr)
    uri = await image_original(harness, animated(2), "image/gif")
    first = await verify(handler, artifact_uri=uri, quotation="frame 2")
    assert first.result["matches"][0]["citation"]["excerpt"] == "frame 2"
    worker.renamed = True
    other = await document_call(ocr, "image_ocr", APP_A, artifact_uri=uri, languages=["eng"])
    assert other.result is not None, other.issues
    assert other.result["blocks"][0]["text"] == "word 1"
    again = await verify(handler, artifact_uri=uri, quotation="frame 2")
    (match,) = again.result["matches"]
    assert match["citation"]["excerpt"] == "frame 2"
    assert match["citation"]["citation_id"] == first.result["matches"][0]["citation"]["citation_id"]
