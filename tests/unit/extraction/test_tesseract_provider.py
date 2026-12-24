"""The ``tesseract`` OCR provider's concurrency bound (T-441).

The OCR worker is replaced by a stand-in that counts how many recognitions run at once, so the test needs neither
tesserocr nor Tesseract's language data.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator

import pytest
from retrieval_fixtures import Cancel, limits

from grenslan.extraction import ocr_provider
from grenslan.extraction.running import worker_limits
from grenslan.extraction.worker import ExtractionUnavailable
from grenslan.providers.contract import (
    InputResource,
    OCRRequest,
    ProviderExecutionContext,
    Selection,
    StagedResource,
)

PDF_BYTES = b"%PDF-1.7\n"


class Resources:
    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield PDF_BYTES

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("nothing is staged")


def execution() -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="tesseract",
        deadline_monotonic=time.monotonic() + 30,
        limits=limits(),
        budget_handle="budget",
        resource_scope=(),
        resources=Resources(),
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )


@pytest.mark.gate("I-G07")
async def test_recognitions_hold_at_most_max_concurrency_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Six concurrent recognitions on a provider limited to two never run more than two workers at once."""
    running = peak = 0

    async def slow(*args: object, **kwargs: object) -> object:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        raise ExtractionUnavailable("stand-in worker")

    monkeypatch.setattr(ocr_provider, "_engine_version", lambda: "5.5.4")
    monkeypatch.setattr(ocr_provider, "run_extraction", slow)
    provider = ocr_provider.TesseractProvider(("eng",), 2, worker_limits(limits()))
    monkeypatch.setattr(provider, "_fields", lambda request: ([1], {"languages": ["eng"]}))
    resource = InputResource("res_1", "application/pdf", len(PDF_BYTES), hashlib.sha256(PDF_BYTES).hexdigest(), "pdf")
    request = OCRRequest(resource, selection=Selection(pages=(1,)))
    results = await asyncio.gather(*(provider.recognize(request, execution()) for _ in range(6)))
    assert [issue.code for result in results for issue in result.issues] == ["provider_unavailable"] * 6
    assert peak == 2
