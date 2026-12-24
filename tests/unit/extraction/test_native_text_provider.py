"""The native-text content provider: registration, inspect through the worker, and failure mapping (PC-039, PC-052)."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import importlib.metadata
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from retrieval_fixtures import Cancel, limits

from grenslan import __version__
from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import provider as native_text
from grenslan.extraction import running
from grenslan.extraction.protocol import MAX_BLOCKS, PROTOCOL_VERSION
from grenslan.extraction.replies import Block, DocLink, DocTable, Document, HostFailure, Node, TableCell, parse_reply
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable, WorkerLimits
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_implementations, builtin_registry
from grenslan.providers.contract import (
    ContentRequest,
    FindRequest,
    InputResource,
    Inspection,
    LifecycleContext,
    Locator,
    ProviderExecutionContext,
    ProviderResult,
    Range,
    ReadRequest,
    Selection,
    StagedResource,
)
from grenslan.providers.registry import ProviderRegistrationError

pytestmark = pytest.mark.gate("E-G08")

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
GOLDEN = (Path(__file__).with_name("pages") / "golden-article.html").read_bytes()


def with_native_text(**overrides: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    provider: dict[str, Any] = {"family": "content", "implementation": "native-text", "enabled": True, "limits": {}}
    provider.update(overrides)
    data["providers"]["text"] = provider
    data["routing"]["content"] = ["text"]
    return data


def create(**overrides: Any) -> native_text.NativeTextProvider:
    registry = builtin_registry()
    config = validate_provider_config(with_native_text(**overrides), registry.specs())
    provider, _ = registry.create("text", config, resolver=system_resolver)
    assert isinstance(provider, native_text.NativeTextProvider)
    return provider


class Resources:
    """Request-local bytes by handle, as the core's staging serves them."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.reads = 0

    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        self.reads += 1
        for start in range(0, len(self.data), 4096):
            yield self.data[start : start + 4096]

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("inspect stages nothing")


def resource(data: bytes, media_type: str = "text/html") -> InputResource:
    return InputResource("res_1", media_type, len(data), hashlib.sha256(data).hexdigest(), "html")


def execution(resources: Resources, seconds: float = 30, **limit_overrides: int) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="text",
        deadline_monotonic=time.monotonic() + seconds,
        limits=limits(**limit_overrides),
        budget_handle="budget",
        resource_scope=(),
        resources=resources,
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )


def test_registry_lists_native_text() -> None:
    listed = {item.implementation_id: item for item in builtin_implementations()}
    assert listed["native-text"].family == "content"


NATIVE_FORMATS = ("html", "xhtml", "text", "markdown", "json", "xml", "csv", "tsv")


def test_the_provider_declares_inspect_read_and_find_for_every_native_format() -> None:
    registry = builtin_registry()
    config = validate_provider_config(with_native_text(), registry.specs())
    _, description = registry.create("text", config, resolver=system_resolver)
    assert [(item.capability, item.formats) for item in description.capabilities][:3] == [
        ("content.inspect", NATIVE_FORMATS),
        ("content.read", NATIVE_FORMATS),
        ("content.find", NATIVE_FORMATS),
    ]


def test_the_provider_declares_tables_for_csv_tsv_html_xhtml_markdown() -> None:
    registry = builtin_registry()
    config = validate_provider_config(with_native_text(), registry.specs())
    _, description = registry.create("text", config, resolver=system_resolver)
    (tables,) = [item for item in description.capabilities if item.capability == "content.tables"]
    assert tables.formats == ("html", "xhtml", "markdown", "csv", "tsv")


SCOPES = {"network_scope": "arxiv_api", "disclosure_scope": "search_queries"}


@pytest.mark.parametrize("overrides", [{"endpoint": {"url": "https://export.arxiv.org/"}, **SCOPES}, SCOPES])
def test_network_settings_are_refused(overrides: dict[str, Any]) -> None:
    registry = builtin_registry()
    with pytest.raises(ProviderRegistrationError, match="no network"):
        registry.check(validate_provider_config(with_native_text(**overrides), registry.specs()))


@pytest.mark.slow
@pytest.mark.gate("E-G03")
async def test_inspect_golden_html() -> None:
    result = await create().inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN)))
    assert result.outcome == "completed"
    inspection = result.value
    assert isinstance(inspection, Inspection)
    assert inspection.detected_format == "html"
    assert inspection.metadata.title == "Measuring River Flow"
    assert inspection.metadata.authors == ("Dana Okafor",)
    assert inspection.metadata.published_at == "2026-03-14"
    assert [(node.type, node.label) for node in inspection.structure if node.type == "heading"] == [
        ("heading", "Measuring River Flow"),
        ("heading", "The velocity-area method"),
        ("heading", "Worked example"),
    ]
    assert [heading.level for heading in inspection.metadata.table_of_contents] == [1, 2, 2]
    assert [node.label for node in inspection.structure if node.type == "link"] == [
        "https://example.test/standards/iso-748",
        "/notes/discharge-examples",
    ]
    assert inspection.coverage.complete


async def test_oversize_input_is_refused_without_a_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(*args: object, **kwargs: object) -> Document:
        raise AssertionError("no worker may start")

    monkeypatch.setattr(native_text, "run_extraction", never)
    resources = Resources(b"x" * 4096)
    result = await create().inspect(
        ContentRequest(resource(resources.data)), execution(resources, max_input_bytes=1024)
    )
    assert result.outcome == "failed"
    assert [issue.code for issue in result.issues] == ["resource_limit"]


async def test_concurrency_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    running = 0
    peak = 0

    async def slow(*args: object, **kwargs: object) -> Document:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return facts()

    monkeypatch.setattr(native_text, "run_extraction", slow)
    provider = create(limits={"max_concurrency": 2})
    results = await asyncio.gather(
        *(provider.inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN))) for _ in range(6))
    )
    assert all(result.outcome == "completed" for result in results)
    assert peak == 2


FAILURES: list[tuple[BaseException | HostFailure, str, str]] = [
    (HostFailure("malformed", "bad"), "failed", "extraction_failed"),
    (HostFailure("unsupported", "none"), "failed", "unsupported_capability"),
    (HostFailure("limit", "deep"), "failed", "resource_limit"),
    (ExtractionFailed("timeout", "late"), "timed_out", "timeout"),
    (ExtractionFailed("cancelled", "stop"), "cancelled", "cancelled"),
    (ExtractionFailed("resource_limit", "big"), "failed", "resource_limit"),
    (ExtractionFailed("crashed", "died"), "failed", "extraction_failed"),
    (ExtractionFailed("protocol", "garbage"), "failed", "extraction_failed"),
    (ExtractionUnavailable("no namespaces"), "failed", "provider_unavailable"),
]


@pytest.mark.parametrize(("failure", "outcome", "code"), FAILURES)
async def test_failure_maps_to_issue(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException | HostFailure, outcome: str, code: str
) -> None:
    async def fail(*args: object, **kwargs: object) -> Document | HostFailure:
        if isinstance(failure, HostFailure):
            return failure
        raise failure

    monkeypatch.setattr(native_text, "run_extraction", fail)
    result: ProviderResult[Inspection] = await create().inspect(
        ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN))
    )
    assert (result.outcome, [issue.code for issue in result.issues]) == (outcome, [code])
    assert result.value is None


def test_worker_limits_come_from_the_execution_limits() -> None:
    assert running.worker_limits(limits(max_memory_bytes=1 << 28, max_cpu_ms=2500)) == WorkerLimits(
        memory_bytes=1 << 28,
        cpu_seconds=3,
        output_bytes=limits().max_output_bytes,
        input_bytes=limits().max_input_bytes,
        recursion=limits().max_recursion,
        items=limits().max_items,
        pixels=limits().max_pixels,
        expansion_bytes=limits().max_expansion_bytes,
    )


def facts(**overrides: object) -> Document:
    values: dict[str, Any] = {
        "format": "html",
        "metadata": {},
        "blocks": (),
        "links": (),
        "nodes": (),
        "columns": (),
        "truncated": False,
    }
    values.update(overrides)
    return Document(**values)


async def test_a_truncated_inspection_is_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    async def truncated(*args: object, **kwargs: object) -> Document:
        return facts(blocks=(Block("heading", "Only", level=1),), truncated=True)

    monkeypatch.setattr(native_text, "run_extraction", truncated)
    result = await create().inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN)))
    assert result.outcome == "partial"
    assert [issue.code for issue in result.issues] == ["resource_limit"]
    assert result.value is not None
    assert not result.value.coverage.complete


async def busy(*args: object, **kwargs: object) -> Document:
    await asyncio.sleep(5)
    return facts()


async def test_waiting_for_a_worker_slot_ends_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_text, "run_extraction", busy)
    provider = create(limits={"max_concurrency": 1})
    holder = asyncio.create_task(provider.inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN))))
    await asyncio.sleep(0.05)
    started = time.monotonic()
    result = await provider.inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN), seconds=0.2))
    assert time.monotonic() - started < 1
    assert (result.outcome, [issue.code for issue in result.issues]) == ("timed_out", ["timeout"])
    holder.cancel()


async def test_waiting_for_a_worker_slot_ends_on_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_text, "run_extraction", busy)
    provider = create(limits={"max_concurrency": 1})
    holder = asyncio.create_task(provider.inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN))))
    await asyncio.sleep(0.05)
    waiting = execution(Resources(GOLDEN))
    asyncio.get_running_loop().call_later(0.1, waiting.cancellation.cancel)  # type: ignore[attr-defined]
    started = time.monotonic()
    result = await provider.inspect(ContentRequest(resource(GOLDEN)), waiting)
    assert time.monotonic() - started < 1
    assert (result.outcome, [issue.code for issue in result.issues]) == ("cancelled", ["cancelled"])
    holder.cancel()


class FailingResources(Resources):
    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield b"<html>"
        raise OSError("the staged capture is gone")


async def test_a_capture_that_cannot_be_read_is_a_result() -> None:
    resources = FailingResources(GOLDEN)
    result = await create().inspect(ContentRequest(resource(GOLDEN)), execution(resources))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["internal_error"])


def lifecycle(seconds: float = 10) -> LifecycleContext:
    return LifecycleContext(provider_id="text", deadline_monotonic=time.monotonic() + seconds, cancellation=Cancel())


async def test_initialize_is_ready_when_the_worker_can_be_confined(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fine(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(native_text, "confinement_problem", fine)
    provider = create()
    result = await provider.initialize(lifecycle())
    assert result.outcome == "completed"
    assert (await provider.health(lifecycle())).state == "ready"


async def test_initialize_is_unavailable_when_the_worker_cannot_be_confined(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(*args: object, **kwargs: object) -> str:
        return "the parser worker could not be confined on this host"

    monkeypatch.setattr(native_text, "confinement_problem", refused)
    provider = create()
    result = await provider.initialize(lifecycle())
    assert result.outcome == "failed"
    assert [issue.code for issue in result.issues] == ["provider_unavailable"]
    health = await provider.health(lifecycle())
    assert (health.state, health.unavailable_capabilities) == (
        "unavailable",
        ("content.inspect", "content.read", "content.find", "content.tables"),
    )


MARKDOWN = Document(
    format="markdown",
    metadata={"title": "Flow"},
    blocks=(
        Block("heading", "Flow", level=1),
        Block("paragraph", "See the standard for flow."),
        Block("code", "q = 1"),
        Block("heading", "Method", level=2),
        Block("list_item", "Measure the flow width."),
    ),
    links=(DocLink("https://example.test/std", "the standard", 2),),
    nodes=(),
    columns=(),
    truncated=False,
)


class Worker:
    """A stand-in for the confined worker that returns one document and records what it was asked."""

    def __init__(self, document: Document) -> None:
        self.document = document
        self.calls: list[tuple[str, str | None, bytes]] = []

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: object) -> Document:
        self.calls.append((media_type, format, body))
        return self.document


def given(monkeypatch: pytest.MonkeyPatch, document: Document) -> Worker:
    worker = Worker(document)
    monkeypatch.setattr(native_text, "run_extraction", worker)
    return worker


def content(data: bytes = b"# Flow", media_type: str = "text/markdown", **request: Any) -> ContentRequest:
    staged = InputResource("res_1", media_type, len(data), hashlib.sha256(data).hexdigest())
    return ContentRequest(staged, **request)


def run_read(data: bytes = b"# Flow", **request: Any) -> ReadRequest:
    representation = request.pop("representation", "text")
    max_chars = request.pop("max_chars", None)
    return ReadRequest(content(data, **request), representation, max_chars)


def run_find(query: str, *, case_sensitive: bool = False, match_mode: str = "literal", **request: Any) -> FindRequest:
    max_matches = request.pop("max_matches", 10)
    context_chars = request.pop("context_chars", 5)
    return FindRequest(content(**request), query, case_sensitive, match_mode, max_matches, context_chars)  # type: ignore[arg-type]


async def test_the_worker_gets_the_declared_media_type_and_any_requested_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = given(monkeypatch, MARKDOWN)
    staged = InputResource("res_1", "text/plain", 6, hashlib.sha256(b"# Flow").hexdigest(), "markdown")
    await create().inspect(ContentRequest(staged), execution(Resources(b"# Flow")))
    assert worker.calls == [("text/plain", "markdown", b"# Flow")]


async def test_inspect_lists_sections_code_and_links(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().inspect(content(), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    inspection = result.value
    assert inspection is not None
    assert inspection.detected_format == "markdown"
    assert [(heading.title, heading.level, heading.locator) for heading in inspection.metadata.table_of_contents] == [
        ("Flow", 1, Locator(type="section", section="1", heading="Flow")),
        ("Method", 2, Locator(type="section", section="2", heading="Method")),
    ]
    assert [(node.type, node.label) for node in inspection.structure] == [
        ("heading", "Flow"),
        ("heading", "Method"),
        ("code", "q = 1"),
        ("link", "https://example.test/std"),
    ]
    link = inspection.structure[-1]
    assert link.locator.paragraph == 2
    assert link.locator.section == "1"
    assert inspection.coverage.complete
    assert inspection.coverage.description is None


async def test_inspect_lists_json_containers(monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document(
        "json",
        {},
        (Block("value", "1", path="/a/0"),),
        (),
        (Node("", "object", 1), Node("/a", "array", 1)),
        (),
        False,
    )
    given(monkeypatch, document)
    result = await create().inspect(content(b"{}", "application/json"), execution(Resources(b"{}")))
    assert result.value is not None
    assert [(n.type, n.locator, n.label, n.count, n.value_type) for n in result.value.structure] == [
        ("path", Locator(type="whole"), "", 1, "object"),
        ("path", Locator(type="path", path="/a"), "/a", 1, "array"),
    ]


async def test_inspect_lists_columns_and_counts_records(monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document(
        "csv",
        {},
        (Block("header", "a\tb"), Block("record", "1\t2", record=1), Block("record", "3\t4", record=2)),
        (),
        (),
        ("a", "b"),
        False,
    )
    given(monkeypatch, document)
    result = await create().inspect(content(b"a,b", "text/csv"), execution(Resources(b"a,b")))
    assert result.value is not None
    assert [(n.type, n.label, n.count) for n in result.value.structure] == [
        ("column", "a", None),
        ("column", "b", None),
        ("record", None, 2),
    ]


async def test_inspect_counts_paragraphs_of_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    document = Document("text", {}, (Block("paragraph", "a"), Block("paragraph", "b")), (), (), (), False)
    given(monkeypatch, document)
    result = await create().inspect(content(b"a", "text/plain"), execution(Resources(b"a")))
    assert result.value is not None
    assert [(n.type, n.count) for n in result.value.structure] == [("paragraph", 2)]


async def test_a_format_other_than_the_declared_one_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, Document("json", {}, (Block("value", "1"),), (), (), (), False))
    result = await create().inspect(content(b"1", "text/html; charset=utf-8"), execution(Resources(b"1")))
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.detected_format == "json"
    assert result.value.coverage.description == "The content is json, although it was declared as text/html."


async def test_html_declared_and_xhtml_detected_is_not_a_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, Document("xhtml", {}, (Block("paragraph", "x"),), (), (), (), False))
    result = await create().inspect(content(b"x", "text/html"), execution(Resources(b"x")))
    assert result.value is not None
    assert result.value.coverage.description is None


async def test_read_returns_passages_with_locators_and_links(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().read(run_read(selection=Selection(section="1")), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    read = result.value
    assert read is not None
    assert [passage.text for passage in read.passages] == [
        "Flow",
        "See the standard for flow.",
        "q = 1",
        "Method",
        "Measure the flow width.",
    ]
    second = read.passages[1]
    assert second.locator == Locator(
        type="paragraph", paragraph=2, section="1", heading="Flow", character_range=Range(6, 32)
    )
    assert second.processing == native_text.processing_record()
    assert [(link.original_url, link.anchor_text, link.relation, link.resolved_url) for link in read.links] == [
        ("https://example.test/std", "the standard", "unknown", None)
    ]
    assert read.coverage.complete


async def test_a_read_cut_at_max_chars_names_where_the_rest_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().read(run_read(max_chars=10), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    read = result.value
    assert read is not None
    assert [passage.text for passage in read.passages] == ["Flow", "See th"]
    assert not read.coverage.complete
    assert read.coverage.omitted == (Locator(type="offset", character_range=Range(12, 72)),)


async def test_a_selection_that_matches_nothing_is_an_empty_complete_read(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().read(run_read(selection=Selection(heading="Absent")), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.passages == ()
    assert result.value.coverage.complete
    assert result.value.coverage.description == "The selection matches nothing in the content."


async def test_an_incompatible_selection_is_an_invalid_request(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().read(run_read(selection=Selection(path="/a")), execution(Resources(b"# Flow")))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["invalid_request"])


@pytest.mark.parametrize(
    "request_",
    [
        run_read(representation="html"),
        run_read(continuation="opaque"),
        run_find("x", match_mode="regex"),
    ],
    ids=["html representation", "continuation", "regex"],
)
async def test_unsupported_requests_start_no_worker(
    monkeypatch: pytest.MonkeyPatch, request_: ReadRequest | FindRequest
) -> None:
    worker = given(monkeypatch, MARKDOWN)
    provider = create()
    resources = Resources(b"# Flow")
    if isinstance(request_, ReadRequest):
        result: ProviderResult[Any] = await provider.read(request_, execution(resources))
    else:
        result = await provider.find(request_, execution(resources))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["unsupported_capability"])
    assert worker.calls == []


@pytest.mark.parametrize(
    "request_",
    [run_read(max_chars=0), run_find(""), run_find("x", max_matches=0), run_find("x", context_chars=-1)],
    ids=["no characters", "empty query", "no matches", "negative context"],
)
async def test_out_of_range_requests_are_invalid(
    monkeypatch: pytest.MonkeyPatch, request_: ReadRequest | FindRequest
) -> None:
    worker = given(monkeypatch, MARKDOWN)
    provider = create()
    if isinstance(request_, ReadRequest):
        result: ProviderResult[Any] = await provider.read(request_, execution(Resources(b"# Flow")))
    else:
        result = await provider.find(request_, execution(Resources(b"# Flow")))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["invalid_request"])
    assert worker.calls == []


async def test_find_returns_matches_with_context_and_locators(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().find(run_find("FLOW"), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    found = result.value
    assert found is not None
    assert [(m.text, m.context_before, m.context_after, m.locator.paragraph) for m in found.matches] == [
        ("Flow", None, None, 1),
        ("flow", " for ", ".", 2),
        ("flow", " the ", " widt", 5),
    ]
    assert found.matches[1].locator.character_range == Range(27, 31)
    assert found.coverage.complete


async def test_find_stopped_at_max_matches_is_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().find(run_find("flow", max_matches=1), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    assert result.value is not None
    assert not result.value.coverage.complete
    assert result.value.coverage.omitted == (Locator(type="offset", character_range=Range(27, 72)),)


async def test_no_match_over_the_whole_content_is_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    result = await create().find(run_find("absent"), execution(Resources(b"# Flow")))
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.matches == ()
    assert result.value.coverage.complete


async def test_a_truncated_document_makes_every_operation_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, Document("text", {}, (Block("paragraph", "cut"),), (), (), (), True))
    provider = create()
    for result in (
        await provider.inspect(content(b"c", "text/plain"), execution(Resources(b"c"))),
        await provider.read(run_read(b"c"), execution(Resources(b"c"))),
        await provider.find(run_find("cut"), execution(Resources(b"c"))),
    ):
        assert result.outcome == "partial"
        assert [issue.code for issue in result.issues] == ["resource_limit"]
        assert result.value is not None
        assert not result.value.coverage.complete


async def test_a_query_longer_than_the_bound_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = given(monkeypatch, MARKDOWN)
    result = await create().find(run_find("a" * (native_text.MAX_QUERY_CHARS + 1)), execution(Resources(b"# Flow")))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["invalid_request"])
    assert worker.calls == []


async def test_a_long_media_type_is_cut_to_its_type_and_charset(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = given(monkeypatch, MARKDOWN)
    media_type = "text/markdown; charset=utf-8; " + "; ".join(f"p{n}=v" for n in range(2000))
    await create().inspect(content(media_type=media_type), execution(Resources(b"# Flow")))
    assert [call[0] for call in worker.calls] == ["text/markdown; charset=utf-8"]


async def test_an_overlong_media_type_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = given(monkeypatch, MARKDOWN)
    result = await create().inspect(content(media_type="text/" + "x" * 2000), execution(Resources(b"# Flow")))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["invalid_request"])
    assert worker.calls == []


async def test_a_csv_with_max_items_columns_is_listed_completely(monkeypatch: pytest.MonkeyPatch) -> None:
    names = tuple(f"c{n}" for n in range(3))
    document = Document(
        "csv", {}, (Block("header", "\t".join(names)), Block("record", "1\t2\t3", record=1)), (), (), names, False
    )
    given(monkeypatch, document)
    result = await create().inspect(content(b"c", "text/csv"), execution(Resources(b"c"), max_items=3))
    assert result.outcome == "completed"
    assert result.value is not None
    assert [(n.type, n.label, n.count) for n in result.value.structure] == [
        ("column", "c0", None),
        ("column", "c1", None),
        ("column", "c2", None),
        ("record", None, 1),
    ]
    assert result.value.coverage.complete


class Staging(Resources):
    """Request-local bytes that also keeps what the provider stages."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.staged: list[tuple[bytes, str]] = []

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        data = b"".join([chunk async for chunk in chunks])
        self.staged.append((data, media_type))
        return StagedResource(f"staged_{len(self.staged)}", media_type, len(data), hashlib.sha256(data).hexdigest())


async def test_structured_read_stages_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN)
    staging = Staging(b"# Flow")
    result = await create().read(run_read(representation="structured"), execution(staging))
    assert result.outcome == "completed"
    assert result.value is not None
    (passage,) = result.value.passages
    assert passage.locator == Locator(type="whole")
    assert passage.processing == native_text.processing_record()
    assert passage.text is None
    ((data, media_type),) = staging.staged
    assert media_type == "application/json"
    assert passage.staged == StagedResource("staged_1", "application/json", len(data), hashlib.sha256(data).hexdigest())
    assert parse_reply(data, max_items=MAX_BLOCKS) == MARKDOWN
    assert result.value.coverage.complete


async def test_structured_read_of_a_truncated_document_is_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, dataclasses.replace(MARKDOWN, truncated=True))
    staging = Staging(b"# Flow")
    result = await create().read(run_read(representation="structured"), execution(staging))
    assert result.outcome == "partial"
    assert [issue.code for issue in result.issues] == ["resource_limit"]
    assert result.value is not None
    assert len(staging.staged) == 1


@pytest.mark.parametrize(
    "request_fields",
    [
        {"selection": Selection(heading="Flow")},
        {"continuation": "cont_1"},
        {"max_chars": 10},
    ],
)
async def test_structured_read_refuses_a_selection(
    monkeypatch: pytest.MonkeyPatch, request_fields: dict[str, Any]
) -> None:
    worker = given(monkeypatch, MARKDOWN)
    staging = Staging(b"# Flow")
    result = await create().read(run_read(representation="structured", **request_fields), execution(staging))
    assert (result.outcome, [issue.code for issue in result.issues]) == ("failed", ["invalid_request"])
    assert worker.calls == []
    assert staging.staged == []


def test_processing_names_the_parser_versions() -> None:
    record = native_text.processing_record()
    assert (record.method, record.kind, record.implementation_id) == ("native", "deterministic", "native-text")
    named = dict(record.material_configuration)
    assert named["implementation_version"] == __version__
    assert named["protocol"] == PROTOCOL_VERSION
    for distribution in ("trafilatura", "lxml", "markdown-it-py", "defusedxml"):
        assert named[distribution] == importlib.metadata.version(distribution)


CSV_TABLE = Document(
    "csv",
    {},
    (
        Block("header", "river\tflow"),
        Block("record", "Rhine\t2300", record=1),
        Block("record", "Elbe\t12.50", record=2),
        Block("record", "Oder\t\t", record=3),
    ),
    (),
    (),
    ("river", "flow"),
    False,
    tables=(DocTable(block=1, rows=4, columns=2, records=True, uncertain_rows=(4,)),),
)

MARKDOWN_TABLE = Document(
    "markdown",
    {},
    (Block("heading", "Rivers", level=1), Block("table_row", "River\tFlow"), Block("table_row", "Rhine\t2300")),
    (),
    (),
    (),
    False,
    tables=(
        DocTable(
            block=2,
            rows=2,
            columns=2,
            cells=(
                TableCell(1, 1, "River", header=True),
                TableCell(1, 2, "Flow", header=True),
                TableCell(2, 1, "Rhine"),
                TableCell(2, 2, "2300"),
            ),
        ),
    ),
)


async def test_tables_from_csv_records_are_typed_cells(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, CSV_TABLE)
    result = await create().extract_tables(content(b"x", "text/csv"), execution(Resources(b"x")))
    assert result.outcome == "completed"
    assert result.value is not None
    (table,) = result.value.tables
    cells = {(cell.row, cell.column): cell for cell in table.cells}
    assert (table.row_count, table.column_count) == (4, 2)
    assert cells[(1, 1)].header
    assert (cells[(1, 1)].value, cells[(1, 1)].value_type) == ("river", "text")
    assert (cells[(2, 2)].value, cells[(2, 2)].value_type) == (2300, "number")
    assert (cells[(3, 2)].value, cells[(3, 2)].value_type) == ("12.50", "text")
    assert all(cell.uncertain for cell in table.cells if cell.row == 4)
    assert not any(cell.uncertain for cell in table.cells if cell.row < 4)
    assert cells[(2, 2)].locator == Locator(type="record", record=1, paragraph=2, cells="B2")
    assert result.value.coverage.complete


async def test_tables_of_bounds_cells_and_reports_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, MARKDOWN_TABLE)
    result = await create().extract_tables(content(), execution(Resources(b"# Flow"), max_items=3))
    assert result.outcome == "partial"
    assert result.value is not None
    (table,) = result.value.tables
    assert len(table.cells) == 3
    assert table.locator.heading == "Rivers"
    assert not result.value.coverage.complete


async def test_tables_follow_a_records_selection_with_the_header(monkeypatch: pytest.MonkeyPatch) -> None:
    given(monkeypatch, CSV_TABLE)
    request = content(b"x", "text/csv", selection=Selection(records=Range(2, 3)))
    result = await create().extract_tables(request, execution(Resources(b"x")))
    assert result.value is not None
    (table,) = result.value.tables
    assert sorted({cell.row for cell in table.cells}) == [1, 3]


async def test_tables_are_unsupported_for_formats_without_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    json_document = Document("json", {}, (Block("value", "1"),), (), (), (), False)
    given(monkeypatch, json_document)
    result = await create().extract_tables(content(b"1", "application/json"), execution(Resources(b"1")))
    assert result.outcome == "failed"
    assert [issue.code for issue in result.issues] == ["unsupported_capability"]


async def test_a_declared_format_without_tables_starts_no_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = given(monkeypatch, MARKDOWN)
    staged = InputResource("res_1", "application/json", 2, hashlib.sha256(b"{}").hexdigest(), "json")
    result = await create().extract_tables(ContentRequest(staged), execution(Resources(b"{}")))
    assert [issue.code for issue in result.issues] == ["unsupported_capability"]
    assert worker.calls == []
