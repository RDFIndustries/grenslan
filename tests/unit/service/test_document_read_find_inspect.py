"""``document_inspect``, ``document_read`` and ``document_find`` over stored representations (TC-026 to TC-028)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, APP_B, Harness, make_harness
from document_support import Detector, PdfWorker, call, core, providers, upload
from inspect_support import DETAILS, DOCUMENT, INTRO, Worker, original

from grenslan.contracts.envelope import Issue
from grenslan.extraction import families
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import Block, Detected, DocTable, Document, Node
from grenslan.providers.contract import Range, Selection
from grenslan.service.document_tools import (
    DocumentFindHandler,
    DocumentInspectHandler,
    DocumentReadHandler,
    scope_of,
)
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings
from grenslan.service.web_inspect import WebReadHandler

ROWS = ("name\tsize", "alpha\t1", "beta\t2", "gamma\t3")
CSV = Document(
    "csv",
    {},
    (Block("header", ROWS[0]), *(Block("record", row, record=index) for index, row in enumerate(ROWS[1:], 1))),
    (),
    (),
    ("name", "size"),
    False,
    tables=(DocTable(1, 4, 2, records=True),),
)
JSON = Document(
    "json",
    {},
    (Block("value", "1", path="/a/x"), Block("value", "2", path="/a/y"), Block("value", "3", path="/b")),
    (),
    (Node("", "object", 2), Node("/a", "object", 2)),
    (),
    False,
)
MARKDOWN = Document("markdown", {}, DOCUMENT.blocks, (), (), (), False)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker()

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", confined)
    monkeypatch.setattr(native_text, "run_extraction", fake)
    monkeypatch.setattr(families, "confinement_problem", confined)
    return fake


class Tools:
    def __init__(self, h: Harness, providing: Any, detector: Detector) -> None:
        derivations = Derivations(h.store, providing)
        self.core = core(h, providing, derivations)
        uploads = Uploads(h.store, UploadSettings(), detect=detector)
        self.inspect = DocumentInspectHandler(self.core, derivations, uploads)
        self.read = DocumentReadHandler(self.core, derivations, uploads)
        self.find = DocumentFindHandler(self.core, derivations, uploads)
        self.web_read = WebReadHandler(self.core)


async def tools(h: Harness, *, pdf: bool = False, detector: Detector | None = None, **limits: int) -> Tools:
    return Tools(h, await providers(pdf=pdf, **limits), detector or Detector())


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


def texts(outcome: Any) -> list[str]:
    return [item["text"] for item in outcome.result["content"]]


async def test_selection_by_section_heading_paragraphs_path_records_character_range(
    harness: Harness, worker: Worker
) -> None:
    t = await tools(harness)
    html = await original(harness)
    by_heading = await call(t.read, "document_read", artifact_uri=html, selection={"heading": "Details"})
    assert texts(by_heading) == ["Details", DETAILS]
    by_section = await call(t.read, "document_read", artifact_uri=html, selection={"section": "1"})
    assert texts(by_section) == ["Intro", INTRO]
    by_paragraphs = await call(
        t.read, "document_read", artifact_uri=html, selection={"paragraphs": {"start": 2, "end": 3}}
    )
    assert texts(by_paragraphs) == [INTRO]
    by_range = await call(
        t.read, "document_read", artifact_uri=html, selection={"character_range": {"start": 0, "end": 5}}
    )
    assert texts(by_range) == ["Intro"]
    assert by_range.result["coverage"]["inspected"] == [{"type": "offset", "character_range": {"start": 0, "end": 5}}]
    nothing = await call(t.read, "document_read", artifact_uri=html, selection={"heading": "Absent"})
    assert nothing.result["content"] == []
    assert nothing.result["coverage"]["inspected"] == []
    assert "matches nothing" in nothing.result["coverage"]["description"]
    found_nothing = await call(t.find, "document_find", artifact_uri=html, query="x", selection={"heading": "Absent"})
    assert found_nothing.result["matches"] == []
    inspected_nothing = await call(t.inspect, "document_inspect", artifact_uri=html, selection={"heading": "Absent"})
    assert inspected_nothing.result["structure"] == []

    worker.document = MARKDOWN
    markdown = await original(harness, b"# Intro", media_type="text/markdown")
    assert texts(await call(t.read, "document_read", artifact_uri=markdown, selection={"heading": "Intro"})) == [
        "Intro",
        INTRO,
    ]

    worker.document = JSON
    json_uri = await original(harness, b"{}", media_type="application/json")
    by_path = await call(t.read, "document_read", artifact_uri=json_uri, selection={"path": "/a"})
    assert texts(by_path) == ["1", "2"]
    assert [item["locator"]["path"] for item in by_path.result["content"]] == ["/a/x", "/a/y"]

    worker.document = CSV
    csv = await original(harness, b"x", media_type="text/csv")
    by_records = await call(t.read, "document_read", artifact_uri=csv, selection={"records": {"start": 2, "end": 4}})
    assert texts(by_records) == ["beta\t2", "gamma\t3"]
    assert [item["locator"]["record"] for item in by_records.result["content"]] == [2, 3]
    found = await call(
        t.find, "document_find", artifact_uri=csv, query="a", selection={"records": {"start": 3, "end": 4}}
    )
    assert {match["locator"]["record"] for match in found.result["matches"]} == {3}
    assert found.result["coverage"]["complete"] is True


async def test_incompatible_selectors_are_invalid(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    for selector, value in (
        ("pages", [1]),
        ("slides", [1]),
        ("frames", [1]),
        ("region", {"x": 0, "y": 0, "width": 1, "height": 1}),
        ("sheet", "Sheet1"),
        ("cells", "A1:B2"),
        ("path", "/a"),
        ("records", {"start": 1, "end": 2}),
    ):
        for handler, tool, extra in (
            (t.read, "document_read", {}),
            (t.find, "document_find", {"query": "water"}),
            (t.inspect, "document_inspect", {}),
        ):
            outcome = await call(handler, tool, artifact_uri=html, selection={selector: value}, **extra)
            assert codes(outcome) == ["invalid_request"], (selector, tool)
            assert selector in outcome.issues[0].message
    worker.document = CSV
    csv = await original(harness, b"x", media_type="text/csv")
    refused = await call(t.read, "document_read", artifact_uri=csv, selection={"path": "/a"})
    assert codes(refused) == ["invalid_request"]
    assert "path" in refused.issues[0].message
    worker.document = MARKDOWN
    markdown = await original(harness, b"# x", media_type="text/markdown")
    refused = await call(t.read, "document_read", artifact_uri=markdown, selection={"records": {"start": 1, "end": 2}})
    assert codes(refused) == ["invalid_request"]
    assert "records" in refused.issues[0].message


def test_scope_of_names_the_refused_selector() -> None:
    chosen = scope_of({"heading": "x"}, "html")
    assert isinstance(chosen, Selection)
    assert chosen.heading == "x"
    refused = scope_of({"heading": "x"}, "csv")
    assert isinstance(refused, Issue)
    assert "heading" in refused.message
    records = scope_of({"records": {"start": 1, "end": 3}}, "tsv")
    assert isinstance(records, Selection)
    assert records.records == Range(1, 3)


@pytest.mark.gate("D-G07")
async def test_selective_read_is_measured(tmp_path: Path, worker: Worker, capsys: pytest.CaptureFixture[str]) -> None:
    harness = make_harness(tmp_path, total_bytes=256 << 20)
    try:
        await _measured(harness, worker, capsys)
    finally:
        await harness.store.shutdown(drain_seconds=0)


async def _measured(harness: Harness, worker: Worker, capsys: pytest.CaptureFixture[str]) -> None:
    rows = 50_000
    worker.document = Document(
        "csv",
        {},
        (Block("header", "id\tvalue"), *(Block("record", f"{n}\tv{n}", record=n) for n in range(1, rows + 1))),
        (),
        (),
        ("id", "value"),
        False,
        tables=(DocTable(1, rows + 1, 2, records=True),),
    )
    t = await tools(harness, max_items=rows + 10, max_output_bytes=64 << 20)
    uri = await upload(harness, b"id,value\n", label="big.csv", media_type="text/csv")
    first = await call(t.read, "document_read", artifact_uri=uri, selection={"records": {"start": 1, "end": 2}})
    assert texts(first) == ["1\tv1"]
    began = time.perf_counter()
    outcome = await call(
        t.read, "document_read", artifact_uri=uri, selection={"records": {"start": 40_000, "end": 40_010}}
    )
    elapsed = time.perf_counter() - began
    assert texts(outcome) == [f"{n}\tv{n}" for n in range(40_000, 40_010)]
    assert len(worker.calls) == 1
    timings = {"records": elapsed}

    sections = 5_000
    worker.document = Document(
        "html",
        {},
        tuple(
            block
            for n in range(1, sections + 1)
            for block in (Block("heading", f"Part {n}", level=2), Block("paragraph", f"Text of part {n}."))
        ),
        (),
        (),
        (),
        False,
    )
    page = await original(harness, b"<html>big</html>")
    await call(t.read, "document_read", artifact_uri=page, selection={"heading": "Part 1"})
    began = time.perf_counter()
    by_heading = await call(t.read, "document_read", artifact_uri=page, selection={"heading": "Part 4000"})
    timings["section"] = time.perf_counter() - began
    assert texts(by_heading) == ["Part 4000", "Text of part 4000."]

    values = 50_000
    worker.document = Document(
        "json",
        {},
        tuple(Block("value", str(n), path=f"/items/{n}") for n in range(values)),
        (),
        (Node("", "object", 1), Node("/items", "array", values)),
        (),
        False,
    )
    tree = await original(harness, b"{}", media_type="application/json")
    await call(t.read, "document_read", artifact_uri=tree, selection={"path": "/items/0"})
    began = time.perf_counter()
    by_path = await call(t.read, "document_read", artifact_uri=tree, selection={"path": "/items/40000"})
    timings["path"] = time.perf_counter() - began
    assert texts(by_path) == ["40000"]
    with capsys.disabled():
        for name, seconds in timings.items():
            print(f"\nD-G07: a {name} selection of a large stored document read in {seconds * 1000:.1f} ms")
    assert max(timings.values()) < 5.0


async def test_layout_and_ocr_methods_are_unsupported(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    for method in ("layout", "ocr"):
        read = await call(t.read, "document_read", artifact_uri=html, method=method)
        found = await call(t.find, "document_find", artifact_uri=html, query="water", method=method)
        assert codes(read) == codes(found) == ["unsupported_capability"]
    for method in ("auto", "native"):
        assert (await call(t.read, "document_read", artifact_uri=html, method=method)).result is not None


async def test_image_html_and_model_ocr_are_unsupported(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    for extra in (
        {"representation": "image"},
        {"representation": "html"},
        {"method": "ocr", "ocr_provider": "any"},
        {"method": "ocr", "allow_model_assisted_ocr": True},
    ):
        outcome = await call(t.read, "document_read", artifact_uri=html, **extra)
        assert codes(outcome) == ["unsupported_capability"], extra
    assert worker.calls == []


async def test_interpretation_without_intelligence_answers_the_text_alone(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    outcome = await call(t.read, "document_read", artifact_uri=html, interpretation={"capability": "summarization"})
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["unsupported_capability"]
    assert outcome.result["content"]
    assert all(item["processing"]["kind"] != "generated" for item in outcome.result["content"])


async def test_regex_is_unsupported(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    outcome = await call(t.find, "document_find", artifact_uri=html, query="w.ter", match_mode="regex")
    assert codes(outcome) == ["unsupported_capability"]


async def test_read_original_returns_a_reference_and_metadata_returns_metadata(
    harness: Harness, worker: Worker
) -> None:
    t = await tools(harness)
    html = await original(harness)
    plain = await call(t.read, "document_read", artifact_uri=html)
    referenced = await call(t.read, "document_read", artifact_uri=html, representation="original")
    assert referenced.result["content"] == []
    assert [artifact["uri"] for artifact in referenced.result["artifacts"]] == [html]
    assert referenced.result["coverage"]["complete"] is True
    described = await call(t.read, "document_read", artifact_uri=html, representation="metadata")
    (item,) = described.result["content"]
    assert item["media_type"] == "application/json"
    assert item["text"] == '{"title": "Flow"}'
    structured = await call(t.read, "document_read", artifact_uri=html, representation="structured")
    assert texts(structured) == texts(plain)
    assert [artifact["representation"] for artifact in structured.result["artifacts"]] == ["structured"]


async def test_inspect_lists_structure_and_tables(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    worker.document = CSV
    csv = await upload(harness, b"x", label="sizes.csv", media_type="text/csv")
    outcome = await call(t.inspect, "document_inspect", artifact_uri=csv)
    result = outcome.result
    assert {node["type"] for node in result["structure"]} == {"table", "column", "record"}
    assert next(node for node in result["structure"] if node["type"] == "record")["count"] == 3
    assert result["metadata"] == {"filename": "sizes.csv"}
    assert result["coverage"]["complete"] is True
    selected = await call(
        t.inspect, "document_inspect", artifact_uri=csv, selection={"records": {"start": 2, "end": 3}}
    )
    assert next(node for node in selected.result["structure"] if node["type"] == "record")["count"] == 1
    assert "table" not in {node["type"] for node in selected.result["structure"]}

    worker.document = DOCUMENT
    html = await original(harness)
    paged = await call(t.inspect, "document_inspect", artifact_uri=html, max_items=2)
    assert [node["type"] for node in paged.result["structure"]] == ["heading", "heading"]
    assert paged.result["coverage"]["complete"] is False
    rest = await call(
        t.inspect, "document_inspect", artifact_uri=html, max_items=2, continuation=paged.result["continuation"]
    )
    assert [node["type"] for node in rest.result["structure"]] == ["link", "link"]
    assert "continuation" not in rest.result


async def test_inspect_a_pdf_upload_uses_the_pdf_provider(
    harness: Harness, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_worker = PdfWorker()
    monkeypatch.setattr(families, "run_extraction", pdf_worker)
    t = await tools(harness, pdf=True, detector=Detector(Detected("pdf")))
    uri = await upload(harness, b"%PDF-1.7 ...", label="report.pdf", media_type="application/pdf")
    outcome = await call(t.inspect, "document_inspect", artifact_uri=uri)
    result = outcome.result
    assert result["metadata"]["page_count"] == 12
    assert result["metadata"]["filename"] == "report.pdf"
    assert result["coverage"]["complete"] is True
    assert {item["name"]: item["status"] for item in result["capabilities"]}["document_read"] == "enabled"
    assert worker.calls == []
    without = await tools(harness, detector=Detector(Detected("pdf")))
    assert codes(await call(without.inspect, "document_inspect", artifact_uri=uri)) == ["unsupported_capability"]


async def test_read_find_refuse_binary_formats(harness: Harness, worker: Worker) -> None:
    t = await tools(harness, detector=Detector(Detected("pdf")))
    uri = await upload(harness, b"%PDF-1.7 ...", media_type="application/pdf")
    assert codes(await call(t.read, "document_read", artifact_uri=uri)) == ["unsupported_capability"]
    assert codes(await call(t.find, "document_find", artifact_uri=uri, query="x")) == ["unsupported_capability"]
    # The original stays deliverable.
    referenced = await call(t.read, "document_read", artifact_uri=uri, representation="original")
    assert [artifact["uri"] for artifact in referenced.result["artifacts"]] == [uri]
    assert worker.calls == []


async def test_a_token_from_another_tool_is_refused(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    page = await call(t.read, "document_read", artifact_uri=html, max_chars=3)
    token = page.result["continuation"]
    found = await call(t.find, "document_find", artifact_uri=html, query="water", continuation=token)
    inspected = await call(t.inspect, "document_inspect", artifact_uri=html, continuation=token)
    assert codes(found) == codes(inspected) == ["invalid_request"]
    following = await call(t.read, "document_read", artifact_uri=html, max_chars=3, continuation=token)
    assert texts(following) == ["ro", "W"]


async def test_another_contexts_document_is_not_found(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    uri = await upload(harness, b"words")
    unknown = "grenslan://artifacts/art_" + "A" * 43
    for handler, tool, extra in (
        (t.read, "document_read", {}),
        (t.find, "document_find", {"query": "w"}),
        (t.inspect, "document_inspect", {}),
    ):
        other = await call(handler, tool, APP_B, artifact_uri=uri, **extra)
        missing = await call(handler, tool, APP_A, artifact_uri=unknown, **extra)
        assert codes(other) == ["not_found"]
        assert other.issues == missing.issues
    assert worker.calls == []


async def test_web_and_document_read_agree_on_the_same_capture(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    web = await call(t.web_read, "web_read", resource_uri=html, heading="Details")
    document = await call(t.read, "document_read", artifact_uri=html, selection={"heading": "Details"})
    assert [(item["text"], item["locator"]) for item in web.result["content"]] == [
        (item["text"], item["locator"]) for item in document.result["content"]
    ]
    assert web.result["capture"] == document.result["capture"]
    assert len(worker.calls) == 1


async def test_original_and_metadata_refuse_a_selection_or_continuation(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    for representation in ("original", "metadata"):
        selected = await call(
            t.read, "document_read", artifact_uri=html, representation=representation, selection={"heading": "Intro"}
        )
        continued = await call(
            t.read, "document_read", artifact_uri=html, representation=representation, continuation="cnt_x"
        )
        assert codes(selected) == codes(continued) == ["invalid_request"], representation


def no_content(outcome: Any) -> bool:
    return outcome.result is None or not outcome.result.get("content")


def artifact_id_of(uri: str) -> str:
    return uri.rsplit("/", 1)[1]


@pytest.mark.gate("A-G02")
async def test_a_continuation_after_its_original_is_released_yields_no_content(
    harness: Harness, worker: Worker
) -> None:
    t = await tools(harness)
    html = await original(harness)
    page = await call(t.read, "document_read", artifact_uri=html, max_chars=3)
    token = page.result["continuation"]
    harness.store.release(APP_A, artifact_id_of(html))
    following = await call(t.read, "document_read", artifact_uri=html, max_chars=3, continuation=token)
    assert no_content(following)
    assert codes(following) == ["not_found"]


@pytest.mark.gate("A-G02")
async def test_a_continuation_presented_by_another_context_yields_no_content(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    # The other context holds an identical document of its own, so only the token's binding can refuse it.
    theirs = await original(harness, context=APP_B)
    page = await call(t.read, "document_read", artifact_uri=html, max_chars=3)
    token = page.result["continuation"]
    stolen = await call(t.read, "document_read", APP_B, artifact_uri=theirs, max_chars=3, continuation=token)
    assert no_content(stolen)
    assert codes(stolen) == ["invalid_request"]
    own = await call(t.read, "document_read", APP_B, artifact_uri=theirs, max_chars=3)
    assert texts(own) == texts(page)


@pytest.mark.gate("A-G02")
async def test_derived_artifacts_of_a_released_original_are_not_readable(harness: Harness, worker: Worker) -> None:
    t = await tools(harness)
    html = await original(harness)
    await call(t.read, "document_read", artifact_uri=html)
    derived = [record.artifact_id for record in harness.store._live.values() if record.parent is not None]
    assert derived
    harness.store.release(APP_A, artifact_id_of(html))
    for artifact_id in derived:
        uri = "grenslan://artifacts/" + artifact_id
        for handler, tool, extra in (
            (t.read, "document_read", {}),
            (t.find, "document_find", {"query": "w"}),
            (t.inspect, "document_inspect", {}),
        ):
            answer = await call(handler, tool, APP_A, artifact_uri=uri, **extra)
            assert no_content(answer)
            assert codes(answer) == ["not_found"], (tool, answer.issues)
