"""PDF pages routed to ``pdf-layout`` with a labeled fallback to ``pdf`` (D-G02, D-G06, T-442)."""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import anyio
import pytest
from artifact_support import APP_A, Clock, Harness, make_harness
from document_support import Detector, call, core, provider_data, upload
from pdf_support import PdfWorker, recognize_with
from test_capabilities import REGISTRY

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families, layout_provider, ocr_provider
from grenslan.extraction.replies import Block, Detected, Document, PageFailure
from grenslan.extraction.running import failed
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service.admission import Admission, is_heavy
from grenslan.service.capabilities import CapabilitiesHandler, public_limits
from grenslan.service.document_tools import DocumentReadHandler
from grenslan.service.profiles import profile_tools
from grenslan.service.representations import LAYOUT_RETRY_SECONDS, Derivations
from grenslan.service.uploads import Uploads, UploadSettings


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


class Layout:
    """Stands in for the layout worker: two layout blocks per page, failures by page, or a failure of the call."""

    def __init__(self) -> None:
        self.calls: list[list[int]] = []
        self.failures: dict[int, str] = {}
        self.empty: set[int] = set()
        self.recognized: set[int] = set()
        self.broken: str | None = None
        self.unavailable: str | None = None
        self.languages: list[tuple[str, ...]] = []

    async def __call__(self, provider: layout_provider.LayoutProvider, content: Any, context: Any) -> Any:
        pages = list(content.selection.pages)
        self.calls.append(pages)
        self.languages.append(provider._languages)
        if self.broken is not None:
            return failed("failed", "timeout", self.broken)
        if self.unavailable is not None:
            return failed("failed", "provider_unavailable", self.unavailable)
        blocks: list[Block] = []
        failures: list[PageFailure] = []
        for page in pages:
            if page in self.failures:
                failures.append(PageFailure(page, self.failures[page], "the layout child ran out of memory"))  # type: ignore[arg-type]
                continue
            if page in self.empty:
                continue
            blocks.append(Block("heading", f"Layout heading {page}", level=1, page=page, region=(72, 50, 200, 20)))
            blocks.append(Block("paragraph", f"Layout body {page}", page=page, region=(72, 90, 300, 12)))
            if page in self.recognized:
                blocks.append(
                    Block(
                        "paragraph",
                        f"Figure text {page}",
                        page=page,
                        region=(72, 200, 300, 100),
                        source="ocr",
                        confidence=0.8,
                        uncertain=True,
                    )
                )
        return Document(
            "pdf",
            {},
            tuple(blocks),
            (),
            (),
            (),
            False,
            page=pages[0] if len(pages) == 1 else None,
            page_failures=tuple(failures),
        )


def routing_data(*, tesseract: bool) -> dict[str, Any]:
    data = provider_data(pdf=True)
    data["providers"]["layout"] = {"family": "content", "implementation": "pdf-layout", "enabled": True, "limits": {}}
    data["routing"]["content"] = [*data["routing"]["content"], "layout"]
    if tesseract:
        data["providers"]["reader"] = {
            "family": "ocr",
            "implementation": "tesseract",
            "enabled": True,
            "limits": {},
            "ocr": {"model_assisted": False, "languages": ["eng", "deu"]},
        }
        data["routing"]["ocr"] = ["reader"]
    return data


async def start(data: dict[str, Any]) -> ProviderSet:
    registry = builtin_registry()
    config = validate_provider_config(copy.deepcopy(data), registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver)


@pytest.fixture
def layout(monkeypatch: pytest.MonkeyPatch) -> Layout:
    fake = Layout()

    async def confined(*args: object) -> None:
        return None

    async def pages(provider: Any, content: Any, context: Any) -> Any:
        return await fake(provider, content, context)

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(layout_provider, "verify", lambda path: [])
    monkeypatch.setattr(layout_provider.LayoutProvider, "_pages", pages)
    monkeypatch.setattr(ocr_provider, "missing_languages", lambda languages, *rest: [])
    return fake


class Setup:
    def __init__(self, h: Harness, providing: ProviderSet, worker: PdfWorker) -> None:
        self.h = h
        self.worker = worker
        self.clock = Clock(0.0)
        self.derivations = Derivations(h.store, providing, clock=self.clock)
        shared = core(h, providing, self.derivations)
        documents = Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf")))
        self.read = DocumentReadHandler(shared, self.derivations, documents)

    async def pages(self, uri: str, pages: Sequence[int], **arguments: Any) -> Any:
        return await call(self.read, "document_read", artifact_uri=uri, selection={"pages": list(pages)}, **arguments)


async def setup(
    h: Harness, monkeypatch: pytest.MonkeyPatch, *, tesseract: bool = False, kinds: dict[int, str] | None = None
) -> tuple[Setup, str]:
    worker = PdfWorker(count=12, kinds=kinds)
    monkeypatch.setattr(families, "run_extraction", worker)
    recognize_with(monkeypatch, worker)
    tools = Setup(h, await start(routing_data(tesseract=tesseract)), worker)
    uri = await upload(h, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
    return tools, uri


def texts(outcome: Any) -> list[str]:
    return [item["text"] for item in outcome.result["content"]]


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


@pytest.mark.gate("D-G03")
async def test_auto_prefers_layout(harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout) -> None:
    tools, uri = await setup(harness, monkeypatch)
    outcome = await tools.pages(uri, [1, 2])
    assert outcome.status.value == "completed", outcome.issues
    assert layout.calls == [[1, 2]]
    assert tools.worker.parsed_pages == []
    assert texts(outcome) == ["Layout heading 1", "Layout body 1", "Layout heading 2", "Layout body 2"]


async def test_native_still_reads_the_text_layer(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch)
    outcome = await tools.pages(uri, [1], method="native")
    assert layout.calls == []
    assert texts(outcome) == ["Page 1", "Body of page 1 names Ohm Ω."]
    layered = await tools.pages(uri, [1], method="layout")
    assert layout.calls == [[1]]
    assert texts(layered) == ["Layout heading 1", "Layout body 1"]


@pytest.mark.gate("I-G02")
async def test_a_layout_failure_falls_back_for_that_page_only(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch)
    layout.failures = {2: "limit"}
    outcome = await tools.pages(uri, [1, 2, 3])
    assert outcome.status.value == "partial"
    assert texts(outcome) == [
        "Layout heading 1",
        "Layout body 1",
        "Page 2",
        "Body of page 2 names Ohm Ω.",
        "Layout heading 3",
        "Layout body 3",
    ]
    assert tools.worker.parsed_pages == [[2]]
    assert any("layout" in issue.message for issue in outcome.issues)
    assert outcome.result["coverage"]["complete"] is True


@pytest.mark.gate("I-G02")
async def test_a_failed_layout_call_falls_back_for_its_pages(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch)
    layout.broken = "the layout conversion did not finish before the deadline"
    outcome = await tools.pages(uri, [1, 2])
    assert outcome.status.value == "partial"
    assert texts(outcome)[0] == "Page 1"
    assert codes(outcome) == ["timeout"]


async def test_the_fallback_is_served_until_the_retry_time(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch)
    layout.failures = {2: "limit"}
    await tools.pages(uri, [2])
    tools.clock.advance(LAYOUT_RETRY_SECONDS - 1)
    again = await tools.pages(uri, [2])
    assert layout.calls == [[2]]
    assert tools.worker.parsed_pages == [[2]]
    assert again.status.value == "partial"
    assert texts(again) == ["Page 2", "Body of page 2 names Ohm Ω."]
    assert any("layout" in issue.message for issue in again.issues)


async def test_layout_is_tried_again_after_ten_minutes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    assert LAYOUT_RETRY_SECONDS == 600
    tools, uri = await setup(harness, monkeypatch)
    layout.failures = {2: "limit"}
    await tools.pages(uri, [2])
    tools.clock.advance(LAYOUT_RETRY_SECONDS + 1)
    layout.failures = {}
    again = await tools.pages(uri, [2])
    assert layout.calls == [[2], [2]]
    assert again.status.value == "completed"
    assert texts(again) == ["Layout heading 2", "Layout body 2"]


@pytest.mark.gate("A-G03")
async def test_both_results_keep_resolving(harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout) -> None:
    tools, uri = await setup(harness, monkeypatch)
    layout.failures = {2: "limit"}
    fallback = await tools.pages(uri, [2])
    tools.clock.advance(LAYOUT_RETRY_SECONDS + 1)
    layout.failures = {}
    layered = await tools.pages(uri, [2])
    first = fallback.result["content"][0]
    second = layered.result["content"][0]
    assert (first["processing"]["provider"], second["processing"]["provider"]) == ("pdf", "layout")
    assert first["artifact"]["artifact_id"] != second["artifact"]["artifact_id"]
    for item in (first, second):
        described = harness.store.describe(APP_A, item["artifact"]["artifact_id"])
        assert described.artifact is not None
        assert described.artifact["availability"] == "available"


async def test_without_tesseract_scanned_regions_are_unavailable(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch, kinds={2: "scanned"})
    outcome = await tools.pages(uri, [1, 2])
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["provider_unavailable"]
    assert "Layout body 1" in texts(outcome)
    assert layout.languages == [()]


async def test_with_tesseract_layout_recognizes_in_its_languages(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch, tesseract=True, kinds={2: "scanned"})
    outcome = await tools.pages(uri, [1, 2])
    assert outcome.status.value == "completed", outcome.issues
    assert layout.languages == [("eng", "deu")]


@pytest.mark.gate("D-G03")
async def test_recognized_text_in_a_layout_page_says_so_item_by_item(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch, tesseract=True, kinds={1: "mixed"})
    layout.recognized = {1}
    outcome = await tools.pages(uri, [1])
    kinds = {item["text"]: item["processing"]["kind"] for item in outcome.result["content"]}
    assert kinds == {"Layout heading 1": "deterministic", "Layout body 1": "deterministic", "Figure text 1": "ocr"}


@pytest.mark.gate("I-G02")
async def test_an_unavailable_layout_worker_is_tried_again_next_call(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch)
    layout.unavailable = "the layout worker is still starting"
    first = await tools.pages(uri, [1])
    assert first.status.value == "partial"
    assert "Page 1" in texts(first)
    layout.unavailable = None
    second = await tools.pages(uri, [1])
    assert second.status.value == "completed", second.issues
    assert texts(second) == ["Layout heading 1", "Layout body 1"]


@pytest.mark.gate("D-G03")
async def test_a_scanned_page_layout_found_nothing_on_is_recognized(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch, tesseract=True, kinds={2: "scanned"})
    layout.empty = {2}
    outcome = await tools.pages(uri, [1, 2])
    assert outcome.status.value == "completed", outcome.issues
    assert "Scanned text of page 2" in texts(outcome)
    assert [call["pages"] for call in tools.worker.calls if call.get("operation") == "ocr"] == [[2]]


@pytest.mark.gate("D-G03")
async def test_without_tesseract_an_empty_scanned_page_is_not_complete(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    tools, uri = await setup(harness, monkeypatch, kinds={2: "scanned"})
    layout.empty = {2}
    outcome = await tools.pages(uri, [2])
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["provider_unavailable"]


@pytest.mark.gate("D-G06")
async def test_searches_progress_under_a_pdf_workload() -> None:
    """T-442: layout and OCR reads are heavy, so they never take the slots kept for searches."""
    assert is_heavy("document_read", {"method": "layout"})
    assert is_heavy("document_read", {"method": "ocr"})
    assert is_heavy("document_find", {})
    assert not is_heavy("web_search", {})
    gate = Admission(max_concurrent=3, max_per_application=3, max_waiting=8, reserved_light=1)
    release = anyio.Event()
    searched = anyio.Event()

    async def read() -> None:
        async with gate.slot("app", wait_seconds=30, heavy=True):
            await release.wait()

    async def search() -> None:
        async with gate.slot("app", wait_seconds=1, heavy=False):
            searched.set()

    async with anyio.create_task_group() as group:
        for _ in range(4):
            group.start_soon(read)
        await anyio.sleep(0.01)
        assert gate.running_heavy() == 2
        with anyio.fail_after(1):
            group.start_soon(search)
            await searched.wait()
        release.set()


@pytest.mark.gate("D-G02")
async def test_capabilities_report_layout_unavailable_without_models(monkeypatch: pytest.MonkeyPatch) -> None:
    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(layout_provider, "verify", lambda path: ["heron/model.safetensors: the file is missing"])
    registry = builtin_registry()
    config = validate_provider_config(routing_data(tesseract=False), registry.specs())
    providing = await ProviderSet.start(config, registry, resolver=system_resolver)
    assert providing.state("layout") == "unavailable"
    handler = CapabilitiesHandler(
        registry=REGISTRY,
        providers=providing,
        requirements={"capabilities_get": (), "document_read": ("content.read",)},
        profile_name="full",
        profile=profile_tools("full"),
        limits=public_limits(config),
    )
    entry = handler._entry("document_read")
    assert entry["status"] == "enabled"
    assert "pdf" in entry["formats"]
    assert any("configured for pdf is unavailable" in item for item in entry["limitations"])


def languages_of(item: dict[str, Any]) -> object:
    named = {entry["name"]: entry["value"] for entry in item["processing"]["material_configuration"]}
    return named.get("languages")


@pytest.mark.gate("A-G03")
async def test_after_the_serving_record_changes_earlier_pages_keep_resolving(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, layout: Layout
) -> None:
    """Layout with and without OCR languages are different representations. Once the serving record changes, a
    page made under the earlier one keeps resolving to its own bytes and record, and a new request for it is
    answered under the current record."""
    tools, uri = await setup(harness, monkeypatch, tesseract=True)
    before = (await tools.pages(uri, [1])).result["content"][0]
    assert languages_of(before) == "eng+deu"
    monkeypatch.setattr(tools.derivations, "ocr_languages", lambda: None)
    await tools.pages(uri, [2])
    after = (await tools.pages(uri, [1])).result["content"][0]
    assert languages_of(after) is None
    assert after["artifact"]["artifact_id"] != before["artifact"]["artifact_id"]
    assert layout.calls == [[1], [2], [1]]
    kept = harness.store.describe(APP_A, before["artifact"]["artifact_id"]).artifact
    assert kept is not None
    assert kept["availability"] == "available"
    assert kept["processing"] == before["artifact"]["processing"]
