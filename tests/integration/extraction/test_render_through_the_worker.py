"""PDF rendering, embedded images and the image check through the confined worker (TC-030)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time

import pdf_fixtures as pdfs
import pytest

from grenslan.extraction.replies import Checked, Media, Rendered
from grenslan.extraction.worker import WorkerLimits, run_extraction
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

LIMITS = WorkerLimits(
    memory_bytes=1 << 30,
    cpu_seconds=20,
    output_bytes=64 << 20,
    input_bytes=1 << 24,
    recursion=100,
    items=1000,
    pixels=50_000_000,
)
pytestmark = pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed")


class Never:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


async def worker(body: bytes, media_type: str, operation: str, fields: dict[str, object]) -> object:
    """The confined worker, asked as the PDF provider asks it: the content's format named, as for a PDF."""
    return await run_extraction(
        media_type,
        "pdf" if media_type == "application/pdf" else None,
        body,
        limits=LIMITS,
        deadline_monotonic=time.monotonic() + 30,
        cancellation=Never(),
        operation=operation,  # type: ignore[arg-type]
        fields=fields,
    )


@pytest.mark.gate("D-G08")
async def test_a_confined_render_passes_the_confined_check() -> None:
    region = [72.0, 72.0, 100.0, 50.0]
    rendered = await worker(
        pdfs.native_two_column(),
        "application/pdf",
        "render",
        {"pages": [1, 2], "dpi": 144, "image_format": "png", "region": region, "max_pixels": 50_000_000},
    )
    assert isinstance(rendered, Rendered), rendered
    assert [(image.width, image.height) for image in rendered.images] == [(200, 100), (200, 100)]
    images = [{"size": len(item.data), "media_type": "image/png"} for item in rendered.attachments]
    body = b"".join(item.data for item in rendered.attachments)
    checked = await worker(body, "application/octet-stream", "check", {"images": images, "max_pixels": 50_000_000})
    assert isinstance(checked, Checked), checked
    assert [(image.media_type, image.width, image.height) for image in checked.images] == [("image/png", 200, 100)] * 2


async def test_confined_media_extracts_each_image_once() -> None:
    found = await worker(pdfs.image_heavy(), "application/pdf", "media", {"start": 0, "max_pixels": 50_000_000})
    assert isinstance(found, Media), found
    assert [image.page for image in found.images] == [1, 1, 2]
    assert [attachment.media_type for attachment in found.attachments] == ["image/png", "image/jpeg", "image/png"]
