"""The ``document_*`` tools over PDF pages: selections, page locators, continuation and certainty (TC-026 to TC-029)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from document_support import Detector, call, core, provider_data, started, upload
from pdf_support import PdfWorker, add_ocr, recognize_with

from grenslan.extraction import families
from grenslan.extraction.layout_pool import TEMPLATE_START_SECONDS
from grenslan.extraction.replies import Detected, HostFailure, OutlineEntry
from grenslan.service.document_tools import (
    DocumentFindHandler,
    DocumentInspectHandler,
    DocumentOpenHandler,
    DocumentReadHandler,
    DocumentRenderHandler,
    DocumentTablesHandler,
)
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

OUTLINE = (OutlineEntry(1, "Introduction", 1), OutlineEntry(1, "Methods", 2), OutlineEntry(1, "Results", 4))


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


class Tools:
    def __init__(self, h: Harness, providing: Any) -> None:
        derivations = Derivations(h.store, providing)
        shared = core(h, providing, derivations)
        uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf")))
        self.open = DocumentOpenHandler(shared, derivations, uploads, providing)
        self.inspect = DocumentInspectHandler(shared, derivations, uploads)
        self.read = DocumentReadHandler(shared, derivations, uploads)
        self.find = DocumentFindHandler(shared, derivations, uploads)
        self.tables = DocumentTablesHandler(shared, derivations, uploads)
        self.render = DocumentRenderHandler(shared, derivations, uploads)


async def setup(
    h: Harness, monkeypatch: pytest.MonkeyPatch, worker: PdfWorker, *, ocr: bool = False
) -> tuple[Tools, str]:
    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    recognize_with(monkeypatch, worker)
    data = provider_data(pdf=True)
    tools = Tools(h, await started(add_ocr(data) if ocr else data))
    uri = await upload(h, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
    return tools, uri


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


def pages_of(items: list[dict[str, Any]]) -> list[int]:
    return [item["locator"]["page"] for item in items]


@pytest.mark.gate("D-G07")
async def test_reading_pages_reads_only_those_pages(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker()
    t, uri = await setup(harness, monkeypatch, worker)
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"pages": [3, 5]})
    assert outcome.status.value == "completed"
    assert worker.parsed_pages == [[3, 5]]
    content = outcome.result["content"]
    assert pages_of(content) == [3, 3, 5, 5]
    assert content[0]["text"] == "Page 3"
    assert content[0]["locator"]["region"] == {
        "coordinate_space": "points",
        "x": 72.0,
        "y": 60.0,
        "width": 80.0,
        "height": 16.0,
    }
    assert content[0]["artifact"]["representation"] == "text"
    names = {item["name"]: item["value"] for item in content[0]["processing"]["material_configuration"]}
    assert names["page"] == 3
    assert outcome.result["coverage"]["inspected"] == [{"type": "page", "page": 3}, {"type": "page", "page": 5}]
    assert outcome.result["coverage"]["complete"] is True


async def test_pages_beyond_the_document_are_refused(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(300)
    t, uri = await setup(harness, monkeypatch, worker)
    for pages in ([301], [0], [2, 301]):
        outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"pages": pages})
        assert codes(outcome) == ["invalid_request"]
        assert "300 pages" in outcome.issues[0].message
    assert worker.parsed_pages == []


async def test_a_large_page_selection_continues(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker()
    t, uri = await setup(harness, monkeypatch, worker)
    selection = {"pages": list(range(1, 21))}
    seen: list[int] = []
    token = None
    for _ in range(3):
        arguments: dict[str, Any] = {"artifact_uri": uri, "selection": selection, "max_chars": 100_000}
        if token is not None:
            arguments["continuation"] = token
        outcome = await call(t.read, "document_read", **arguments)
        seen.extend(sorted(set(pages_of(outcome.result["content"]))))
        token = outcome.result.get("continuation")
    assert worker.parsed_pages == [list(range(1, 9)), list(range(9, 17)), list(range(17, 21))]
    assert seen == list(range(1, 21))
    assert token is None
    assert outcome.result["coverage"]["complete"] is True


async def test_a_continuation_with_other_arguments_is_refused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri = await setup(harness, monkeypatch, PdfWorker())
    first = await call(t.read, "document_read", artifact_uri=uri, selection={"pages": list(range(1, 12))})
    token = first.result["continuation"]
    refused = await call(t.read, "document_read", artifact_uri=uri, selection={"pages": [1, 2]}, continuation=token)
    assert codes(refused) == ["invalid_request"]


async def test_paragraphs_need_one_page(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri = await setup(harness, monkeypatch, PdfWorker())
    refused = await call(
        t.read, "document_read", artifact_uri=uri, selection={"pages": [1, 2], "paragraphs": {"start": 1, "end": 2}}
    )
    assert codes(refused) == ["invalid_request"]
    assert codes(
        await call(t.read, "document_read", artifact_uri=uri, selection={"paragraphs": {"start": 1, "end": 2}})
    ) == ["invalid_request"]
    one = await call(
        t.read, "document_read", artifact_uri=uri, selection={"pages": [2], "paragraphs": {"start": 2, "end": 3}}
    )
    assert [item["text"] for item in one.result["content"]] == ["Body of page 2 names Ohm Ω."]
    assert one.result["content"][0]["locator"]["paragraph"] == 2


async def test_a_section_reads_its_outline_pages(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(6, outline=OUTLINE)
    t, uri = await setup(harness, monkeypatch, worker)
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"section": "2"})
    assert worker.parsed_pages == [[2, 3, 4]]
    by_heading = await call(t.read, "document_read", artifact_uri=uri, selection={"heading": "Results"})
    assert sorted(set(pages_of(by_heading.result["content"]))) == [4, 5, 6]
    assert outcome.status.value == "completed"
    unknown = await call(t.read, "document_read", artifact_uri=uri, selection={"section": "9"})
    assert unknown.result["content"] == []


@pytest.mark.gate("D-G03")
async def test_find_reports_page_locators(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri = await setup(harness, monkeypatch, PdfWorker())
    outcome = await call(t.find, "document_find", artifact_uri=uri, query="ohm", selection={"pages": [1, 2]})
    matches = outcome.result["matches"]
    assert pages_of(matches) == [1, 2]
    assert matches[0]["text"] == "Ohm"
    assert matches[0]["locator"]["type"] == "page"
    assert matches[0]["context_before"].endswith("names ")


@pytest.mark.gate("D-G03")
async def test_tables_of_a_page_carry_cell_regions(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    t, uri = await setup(harness, monkeypatch, PdfWorker(tables=frozenset({2})))
    outcome = await call(t.tables, "document_tables", artifact_uri=uri, selection={"pages": [1, 2]})
    (table,) = outcome.result["tables"]
    assert table["locator"]["page"] == 2
    cells = {(cell["row"], cell["column"]): cell for cell in table["cells"]}
    assert cells[2, 2]["value"] == "kN"
    assert cells[2, 2]["locator"]["region"] == {
        "coordinate_space": "points", "x": 172.0, "y": 220.0, "width": 100.0, "height": 20.0,
    }  # fmt: skip
    assert cells[1, 1]["header"] is True


@pytest.mark.gate("D-G03")
async def test_ocr_content_is_marked_uncertain_on_the_wire(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3, kinds={2: "scanned"})
    t, uri = await setup(harness, monkeypatch, worker, ocr=True)
    outcome = await call(t.read, "document_read", artifact_uri=uri)
    methods = {tuple(call["pages"]): call.get("method", call["operation"]) for call in worker.calls if "pages" in call}
    assert methods == {(1, 3): "native", (2,): "ocr"}
    content = outcome.result["content"]
    scanned = [item for item in content if item["locator"]["page"] == 2]
    assert scanned[0]["uncertain"] is True
    assert scanned[0]["confidence"] == 0.9
    assert scanned[0]["confidence_method"] == "tesseract-word-mean"
    assert scanned[0]["processing"]["kind"] == "ocr"
    assert all("uncertain" not in item for item in content if item["locator"]["page"] != 2)
    found = await call(t.find, "document_find", artifact_uri=uri, query="scanned")
    assert found.result["matches"][0]["uncertain"] is True


async def test_methods_are_chosen_by_the_caller(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3, kinds={2: "scanned"})
    t, uri = await setup(harness, monkeypatch, worker, ocr=True)
    await call(t.read, "document_read", artifact_uri=uri, method="native", selection={"pages": [2]})
    await call(t.read, "document_read", artifact_uri=uri, method="ocr", selection={"pages": [1]})
    assert [call["operation"] for call in worker.calls if call.get("operation") in ("parse", "ocr")] == [
        "parse",
        "ocr",
    ]
    layout = await call(t.read, "document_read", artifact_uri=uri, method="layout")
    assert codes(layout) == ["unsupported_capability"]


@pytest.mark.gate("D-G07")
async def test_the_original_is_delivered_when_parsing_fails(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(broken=HostFailure("malformed", "the content is not a PDF that can be opened"))
    t, uri = await setup(harness, monkeypatch, worker)
    failed = await call(t.read, "document_read", artifact_uri=uri)
    assert codes(failed) == ["extraction_failed"]
    original = await call(t.read, "document_read", artifact_uri=uri, representation="original")
    assert original.status.value == "completed"
    assert [artifact["uri"] for artifact in original.result["artifacts"]] == [uri]


@pytest.mark.gate("D-G02")
async def test_document_open_reports_pdf_read_find_tables_supported(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, uri = await setup(harness, monkeypatch, PdfWorker())
    outcome = await call(t.open, "document_open", artifact_uri=uri)
    statuses = {item["name"]: item["status"] for item in outcome.result["capabilities"]}
    assert statuses["document_read"] == statuses["document_find"] == statuses["document_tables"] == "enabled"
    assert statuses["document_inspect"] == "enabled"


def _confined_here() -> bool:
    import subprocess
    import sys

    from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    return subprocess.run(probe, capture_output=True, check=False).returncode != NAMESPACE_UNAVAILABLE  # noqa: S603


async def _measured_tools(h: Harness, monkeypatch: pytest.MonkeyPatch, *, layout: bool) -> tuple[Any, str, list[Any]]:
    """Tools over the real confined workers, with every worker request's operation and pages recorded."""
    import time as clock

    from document_support import provider_data
    from pdf_fixtures import pages as many_pages

    from grenslan.config.provider_config import validate_provider_config
    from grenslan.extraction import layout_pool
    from grenslan.network.backend import system_resolver
    from grenslan.providers.builtin import builtin_registry
    from grenslan.providers.runtime import ProviderSet

    asked: list[Any] = []
    from grenslan.extraction.worker import run_extraction as real_run

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        started = clock.monotonic()
        try:
            return await real_run(*args, **kwargs)
        finally:
            pages = kwargs.get("pages") or (kwargs.get("fields") or {}).get("pages")
            asked.append((kwargs.get("operation"), pages, clock.monotonic() - started))

    real_convert = layout_pool.LayoutPool.convert

    async def converting(self: Any, body: bytes, header: Any, **kwargs: Any) -> bytes:
        started = clock.monotonic()
        try:
            return await real_convert(self, body, header, **kwargs)
        finally:
            asked.append(("layout", tuple(header["pages"]), clock.monotonic() - started))

    monkeypatch.setattr(families, "run_extraction", recorded)
    monkeypatch.setattr(layout_pool.LayoutPool, "convert", converting)
    data = provider_data(pdf=True)
    data["limits"]["max_input_bytes"] = 1 << 26
    if layout:
        models = Path(__file__).parents[3] / ".cache" / "grenslan-models"
        data["limits"]["max_memory_bytes"] = 3 << 30
        data["limits"]["max_cpu_ms"] = 300_000
        data["providers"]["layout"] = {
            "family": "content",
            "implementation": "pdf-layout",
            "enabled": True,
            "limits": {},
            "adapter_settings": {"models_path": str(models)},
        }
        data["routing"]["content"] = [*data["routing"]["content"], "layout"]
    registry = builtin_registry()
    config = validate_provider_config(data, registry.specs())
    providing = await ProviderSet.start(config, registry, resolver=system_resolver)
    tools = Tools(h, providing)
    derivations = tools.read._derivations
    render = DocumentRenderHandler(
        core(h, providing, derivations),
        derivations,
        Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf"))),
    )
    uri = await upload(h, many_pages(300), label="pages-300.pdf", media_type="application/pdf")
    return (tools, render), uri, asked


@pytest.mark.gate("D-G07")
@pytest.mark.parametrize("method", ["native", pytest.param("layout", marks=pytest.mark.slow)])
async def test_selective_page_read_is_measured(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, method: str, record_property: Any
) -> None:
    """Pages 150 to 152 of a 300-page PDF: only they are parsed, and their read and a region render are timed."""
    import time as clock

    from grenslan.extraction.layout_models import verify

    if not _confined_here():
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")
    if method == "layout":
        models = Path(__file__).parents[3] / ".cache" / "grenslan-models"
        if not models.is_dir() or verify(models):
            pytest.skip("the pinned models are not fetched: scripts/fetch_layout_models.py .cache/grenslan-models")
    (tools, render), uri, asked = await _measured_tools(harness, monkeypatch, layout=method == "layout")
    if method == "layout":
        # Loading the layout models can outlast one request's deadline; the worker goes on starting and serves a
        # later request. Start it with another page first, so the timing below is of the selective read alone.
        ends = clock.monotonic() + TEMPLATE_START_SECONDS
        while True:
            warm = await call(tools.read, "document_read", artifact_uri=uri, selection={"pages": [1]}, method=method)
            starting = {issue.code.value for issue in warm.issues} & {"provider_unavailable", "timed_out"}
            if warm.status.value == "completed" or not starting or clock.monotonic() > ends:
                break
        assert warm.status.value == "completed", warm.issues
        asked.clear()
    started = clock.monotonic()
    outcome = await call(
        tools.read, "document_read", artifact_uri=uri, selection={"pages": [150, 151, 152]}, method=method
    )
    read_seconds = clock.monotonic() - started
    assert outcome.status.value == "completed", outcome.issues
    assert sorted(set(pages_of(outcome.result["content"]))) == [150, 151, 152]
    assert outcome.result["content"][0]["text"] == "Page 150"
    parsed = [pages for operation, pages, _ in asked if operation in ("parse", "layout")]
    assert [tuple(pages) for pages in parsed] == [(150, 151, 152)]
    region = {"coordinate_space": "points", "x": 72, "y": 60, "width": 300, "height": 50}
    started = clock.monotonic()
    rendered = await call(
        render, "document_render", artifact_uri=uri, selection={"pages": [151], "region": region}, dpi=150
    )
    render_seconds = clock.monotonic() - started
    assert rendered.status.value == "completed", rendered.issues
    renders = [pages for operation, pages, _ in asked if operation == "render"]
    assert [tuple(pages) for pages in renders] == [(151,)]
    record_property(f"{method}_read_150_152_s", round(read_seconds, 3))
    record_property("region_render_151_s", round(render_seconds, 3))
    print(f"\n{method}: pages 150-152 read in {read_seconds:.3f} s; page 151 region render {render_seconds:.3f} s")


async def test_a_page_past_the_listing_limit_is_classified(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Inspection lists the first ``max_items`` pages; a later scanned page is still recognized under auto."""
    worker = PdfWorker(300, kinds={150: "scanned"})
    t, uri = await setup(harness, monkeypatch, worker, ocr=True)
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"pages": [150]})
    assert outcome.status.value == "completed", outcome.issues
    assert outcome.result["content"][0]["processing"]["kind"] == "ocr"


async def test_a_region_past_the_listing_limit_is_rendered(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(300)
    t, uri = await setup(harness, monkeypatch, worker)
    region = {"coordinate_space": "normalized", "x": 0.1, "y": 0.1, "width": 0.5, "height": 0.25}
    outcome = await call(
        t.render, "document_render", artifact_uri=uri, selection={"pages": [151], "region": region}, dpi=72
    )
    assert outcome.status.value == "completed", outcome.issues
    (call_,) = [call for call in worker.calls if call.get("operation") == "render"]
    assert call_["fields"]["region"] == pytest.approx([61.2, 79.2, 306.0, 198.0])
