"""The native-text content provider: registration, inspect through the worker, and failure mapping (PC-039, PC-052)."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from retrieval_fixtures import Cancel, limits

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import provider as native_text
from grenslan.extraction.replies import HostFailure, HtmlFacts
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable, WorkerLimits
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_implementations, builtin_registry
from grenslan.providers.contract import (
    ContentRequest,
    InputResource,
    Inspection,
    LifecycleContext,
    ProviderExecutionContext,
    ProviderResult,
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


def test_the_provider_declares_content_inspect_for_html() -> None:
    registry = builtin_registry()
    config = validate_provider_config(with_native_text(), registry.specs())
    _, description = registry.create("text", config, resolver=system_resolver)
    assert [(item.capability, item.formats) for item in description.capabilities] == [("content.inspect", ("html",))]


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
    async def never(*args: object, **kwargs: object) -> HtmlFacts:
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

    async def slow(*args: object, **kwargs: object) -> HtmlFacts:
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
    async def fail(*args: object, **kwargs: object) -> HtmlFacts | HostFailure:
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
    assert native_text.worker_limits(limits(max_memory_bytes=1 << 28, max_cpu_ms=2500)) == WorkerLimits(
        memory_bytes=1 << 28,
        cpu_seconds=3,
        output_bytes=limits().max_output_bytes,
        input_bytes=limits().max_input_bytes,
        recursion=limits().max_recursion,
        items=limits().max_items,
    )


def facts(**overrides: object) -> HtmlFacts:
    values: dict[str, Any] = {
        "title": None,
        "author": None,
        "date": None,
        "language": None,
        "site_name": None,
        "description": None,
        "headings": (),
        "links": (),
        "text_chars": 0,
        "truncated": False,
    }
    values.update(overrides)
    return HtmlFacts(**values)


async def test_a_truncated_inspection_is_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    async def truncated(*args: object, **kwargs: object) -> HtmlFacts:
        return facts(headings=((1, "Only"),), truncated=True)

    monkeypatch.setattr(native_text, "run_extraction", truncated)
    result = await create().inspect(ContentRequest(resource(GOLDEN)), execution(Resources(GOLDEN)))
    assert result.outcome == "partial"
    assert [issue.code for issue in result.issues] == ["resource_limit"]
    assert result.value is not None
    assert not result.value.coverage.complete


async def busy(*args: object, **kwargs: object) -> HtmlFacts:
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
    assert (health.state, health.unavailable_capabilities) == ("unavailable", ("content.inspect",))
