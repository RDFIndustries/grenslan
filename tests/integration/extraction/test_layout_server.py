"""Docling in the confined ``layout`` fork server, with the pinned models and no network (D-G05, D-G08)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pdf_fixtures as pdfs
import pytest

from grenslan.extraction.layout_models import verify
from grenslan.extraction.layout_pool import LayoutPool, LayoutSettings
from grenslan.extraction.replies import Document, parse_frame
from grenslan.extraction.worker import WorkerLimits
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

MODELS = Path(__file__).parents[3] / ".cache" / "grenslan-models"
LIMITS = WorkerLimits(
    memory_bytes=3 << 30,
    cpu_seconds=120,
    output_bytes=1 << 20,
    input_bytes=1 << 24,
    recursion=100,
    items=1000,
    temp_bytes=64 << 20,
)
pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed"),
]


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
    if not MODELS.is_dir() or verify(MODELS):
        pytest.skip("the pinned models are not fetched: scripts/fetch_layout_models.py .cache/grenslan-models")


async def test_a_real_child_converts_a_page_offline(record_property: object) -> None:
    """The template loads Docling with no network at all, and forked children convert pages and tables."""
    target = LayoutPool(LayoutSettings(models_path=str(MODELS)), LIMITS)
    try:
        started = time.monotonic()
        frame = await target.convert(
            pdfs.table_symbols(),
            {"pages": [1], "max_items": 1000},
            deadline_monotonic=time.monotonic() + 300,
            cancellation=Never(),
        )
        first = time.monotonic() - started
        found = parse_frame(frame, max_items=1000)
        assert isinstance(found, Document), found
        text = " ".join(block.text for block in found.blocks)
        assert "Measurements" in text
        assert all(block.page == 1 and block.region is not None for block in found.blocks)
        started = time.monotonic()
        again = parse_frame(
            await target.convert(
                pdfs.native_two_column(),
                {"pages": [2], "max_items": 1000},
                deadline_monotonic=time.monotonic() + 300,
                cancellation=Never(),
            ),
            max_items=1000,
        )
        child = time.monotonic() - started
        assert isinstance(again, Document), again
        assert again.blocks
        record_property("first_conversion_with_template_start_s", round(first, 2))  # type: ignore[operator]
        record_property("child_conversion_s", round(child, 2))  # type: ignore[operator]
        print(f"first conversion with template start {first:.2f}s, child conversion {child:.2f}s")
    finally:
        await target.close()
