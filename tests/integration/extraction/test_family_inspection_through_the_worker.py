"""Inspection of one PDF, image and Office file of each format through the confined worker (D-G02)."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from collections.abc import AsyncIterator

import binary_fixtures as fixtures
import pytest
from retrieval_fixtures import Cancel, limits

from grenslan.extraction import families
from grenslan.extraction.worker import WorkerLimits
from grenslan.providers.contract import (
    ContentRequest,
    InputResource,
    Inspection,
    ProviderExecutionContext,
    StagedResource,
)
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

pytestmark = pytest.mark.gate("D-G02")


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


class Resources:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        yield self.data

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        raise AssertionError("inspect stages nothing")


async def inspect(family: families.Family, data: bytes, media_type: str) -> Inspection:
    provider = families.InspectingProvider(family, 1, WorkerLimits(1 << 30, 10, 1 << 20, 1 << 26, 64, 1000))
    resource = InputResource("res_1", media_type, len(data), hashlib.sha256(data).hexdigest(), family.formats[0])
    context = ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="binary",
        deadline_monotonic=time.monotonic() + 60,
        limits=limits(max_memory_bytes=1 << 30, max_cpu_ms=20_000),
        budget_handle="budget",
        resource_scope=(),
        resources=Resources(data),
        cancellation=Cancel(),
        network_scope_id="none",
        disclosure_scope_id="none",
    )
    result = await provider.inspect(ContentRequest(resource), context)
    assert result.outcome == "completed", result.issues
    assert result.value is not None
    return result.value


async def test_pdf_through_the_worker() -> None:
    found = await inspect(families.PDF, fixtures.pdf(4), "application/pdf")
    assert (found.detected_format, found.metadata.page_count, found.metadata.title) == ("pdf", 4, "Report")


@pytest.mark.parametrize(
    ("data", "media_type", "expected"),
    [
        (fixtures.image("PNG"), "image/png", "png"),
        (fixtures.image("JPEG"), "image/jpeg", "jpeg"),
        (fixtures.image("WEBP"), "image/webp", "webp"),
        (fixtures.image("TIFF"), "image/tiff", "tiff"),
        (fixtures.animated_gif(2), "image/gif", "gif"),
    ],
)
async def test_images_through_the_worker(data: bytes, media_type: str, expected: str) -> None:
    found = await inspect(families.IMAGE, data, media_type)
    assert found.detected_format == expected
    assert found.image is not None
    assert found.image.width is not None


@pytest.mark.parametrize(
    ("data", "expected"),
    [(fixtures.docx_file(), "docx"), (fixtures.xlsx_file(3), "xlsx"), (fixtures.pptx_file(2), "pptx")],
)
async def test_office_through_the_worker(data: bytes, expected: str) -> None:
    found = await inspect(families.OFFICE, data, "application/octet-stream")
    assert found.detected_format == expected
    assert (found.metadata.sheet_count, found.metadata.slide_count) == {
        "docx": (None, None),
        "xlsx": (3, None),
        "pptx": (None, 2),
    }[expected]
