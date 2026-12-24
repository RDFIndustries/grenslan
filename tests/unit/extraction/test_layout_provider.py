"""The ``pdf-layout`` content provider: its configuration, what it refuses and when it is unavailable (D-G05)."""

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
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.extraction import layout_provider
from grenslan.extraction.layout_pool import LayoutPool, LayoutSettings
from grenslan.extraction.worker import ExtractionUnavailable
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import (
    ContentRequest,
    InputResource,
    LifecycleContext,
    ProviderExecutionContext,
    Selection,
    StagedResource,
)

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
PDF_BYTES = b"%PDF-1.7\n"


def configured(adapter_settings: dict[str, Any] | None = None) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    provider: dict[str, Any] = {"family": "content", "implementation": "pdf-layout", "enabled": True, "limits": {}}
    if adapter_settings is not None:
        provider["adapter_settings"] = adapter_settings
    data["providers"]["layout"] = provider
    return data


def create(adapter_settings: dict[str, Any] | None = None) -> layout_provider.LayoutProvider:
    registry = builtin_registry()
    config = validate_provider_config(configured(adapter_settings), registry.specs())
    created, _ = registry.create("layout", config, resolver=system_resolver)
    assert isinstance(created, layout_provider.LayoutProvider)
    return created


class Resources:
    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield PDF_BYTES

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("nothing is staged")


def execution() -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="layout",
        deadline_monotonic=time.monotonic() + 30,
        limits=limits(),
        budget_handle="budget",
        resource_scope=(),
        resources=Resources(),
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )


def request(pages: tuple[int, ...] = (1,), method: Any = "layout") -> ContentRequest:
    resource = InputResource("res_1", "application/pdf", len(PDF_BYTES), hashlib.sha256(PDF_BYTES).hexdigest(), "pdf")
    return ContentRequest(resource, selection=Selection(pages=pages), method=method)


def test_the_settings_reach_the_provider() -> None:
    created = create({"device": "cuda", "recycle_after": 5, "models_path": "/srv/models"})
    assert created._settings == LayoutSettings(device="cuda", recycle_after=5, models_path="/srv/models")
    assert created.page_limit == layout_provider.LAYOUT_PAGES_GPU
    assert create().page_limit == layout_provider.LAYOUT_PAGES


@pytest.mark.parametrize(
    "settings",
    [{"device": "tpu"}, {"recycle_after": 0}, {"models_path": "relative"}, {"unknown": 1}],
)
def test_settings_outside_the_closed_schema_are_refused(settings: dict[str, Any]) -> None:
    with pytest.raises(ConfigValidationError):
        validate_provider_config(configured(settings), builtin_registry().specs())


def test_it_offers_only_reading_finding_and_tables() -> None:
    described = create().describe()
    assert {item.capability for item in described.capabilities} == {"content.read", "content.find", "content.tables"}
    assert all(item.formats == ("pdf",) for item in described.capabilities)


async def test_missing_models_make_it_unavailable(tmp_path: Path) -> None:
    created = create({"models_path": str(tmp_path)})
    context = LifecycleContext(provider_id="layout", deadline_monotonic=time.monotonic() + 30, cancellation=Cancel())
    result = await created.initialize(context)
    assert result.outcome == "failed"
    assert result.value is not None
    assert result.value.state == "unavailable"
    assert "models" in result.issues[0].message


@pytest.mark.parametrize(
    ("pages", "method", "code"),
    [
        ((), "layout", "invalid_request"),
        ((1,), "native", "unsupported_capability"),
        ((1,), "ocr", "unsupported_capability"),
        (tuple(range(1, layout_provider.LAYOUT_PAGES + 2)), "layout", "invalid_request"),
    ],
)
async def test_requests_it_cannot_serve_are_refused_before_any_work(
    pages: tuple[int, ...], method: str, code: str
) -> None:
    created = create()
    result = await created.extract_tables(request(pages, method), execution())
    assert result.outcome == "failed"
    assert result.issues[0].code == code
    assert created._pool is None


def test_the_processing_record_names_docling_and_the_ocr_languages() -> None:
    plain = dict(layout_provider.layout_processing(()).material_configuration)
    assert plain.keys() >= {"implementation_version", "protocol", "docling", "pymupdf"}
    assert "languages" not in plain
    recognizing = layout_provider.layout_processing(("eng", "deu"))
    assert recognizing.method == "layout"
    assert recognizing.implementation_id == "pdf-layout"
    assert dict(recognizing.material_configuration)["languages"] == "eng+deu"


def test_changing_the_ocr_languages_replaces_the_pool() -> None:
    created = create()
    created._layout_pool(created._probe_limits)
    pool = created._pool
    created.use_ocr(["eng"])
    assert created._pool is None
    created._layout_pool(created._probe_limits)
    assert created._pool is not pool


async def test_a_replaced_pool_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    created = create()
    closed: list[object] = []

    async def close(self: LayoutPool) -> None:
        closed.append(self)

    monkeypatch.setattr(LayoutPool, "close", close)
    created._layout_pool(created._probe_limits)
    pool = created._pool
    created.use_ocr(["eng"])
    context = LifecycleContext(provider_id="layout", deadline_monotonic=time.monotonic() + 30, cancellation=Cancel())
    await created.shutdown(context)
    assert closed == [pool]


@pytest.mark.gate("I-G07")
async def test_conversions_hold_at_most_max_concurrency_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Six concurrent reads of a provider limited to two never run more than two conversions at once (T-441)."""
    data = configured()
    data["providers"]["layout"]["limits"] = {"max_concurrency": 2}
    registry = builtin_registry()
    created, _ = registry.create("layout", validate_provider_config(data, registry.specs()), resolver=system_resolver)
    assert isinstance(created, layout_provider.LayoutProvider)
    running = peak = 0

    class SlowPool:
        async def convert(self, *args: object, **kwargs: object) -> bytes:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1
            raise ExtractionUnavailable("stand-in worker")

    monkeypatch.setattr(created, "_layout_pool", lambda limits: SlowPool())
    results = await asyncio.gather(*(created.extract_tables(request(), execution()) for _ in range(6)))
    assert [issue.code for result in results for issue in result.issues] == ["provider_unavailable"] * 6
    assert peak == 2
