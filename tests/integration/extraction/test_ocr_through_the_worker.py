"""Tesseract OCR through the confined worker (PC-047, D-G08)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pdf_fixtures as pdfs
import pytest

from grenslan.extraction.ocr import tessdata_directory
from grenslan.extraction.replies import Document, HostFailure
from grenslan.extraction.worker import WorkerLimits, run_extraction
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

LIMITS = WorkerLimits(
    memory_bytes=1 << 30,
    cpu_seconds=60,
    output_bytes=1 << 20,
    input_bytes=1 << 24,
    recursion=100,
    items=1000,
    pixels=50_000_000,
)
TESSDATA = tessdata_directory(["eng"])
pytestmark = [
    pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed"),
    pytest.mark.skipif(TESSDATA is None, reason="no English Tesseract data installed"),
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


async def recognized(tessdata: Path) -> object:
    return await run_extraction(
        "application/pdf",
        None,
        pdfs.scanned(300),
        limits=LIMITS,
        deadline_monotonic=time.monotonic() + 60,
        cancellation=Never(),
        operation="ocr",
        pages=[1],
        fields={"languages": ["eng"], "tessdata": str(tessdata)},
    )


@pytest.mark.gate("D-G03")
async def test_a_scanned_page_is_recognized_in_the_confined_worker() -> None:
    assert TESSDATA is not None
    found = await recognized(TESSDATA)
    assert isinstance(found, Document), found
    text = " ".join(" ".join(block.text for block in found.blocks).split())
    assert pdfs.character_error_rate(text, " ".join(pdfs.SCANNED_TEXT.split())) <= 0.02
    assert all(block.source == "ocr" and block.uncertain for block in found.blocks)


@pytest.mark.gate("D-G08")
async def test_the_ocr_worker_has_no_host_files(tmp_path: Path) -> None:
    """Language data copied to a host directory outside the worker's read-only root cannot be loaded in it."""
    assert TESSDATA is not None
    outside = tmp_path / "tessdata"
    outside.mkdir()
    shutil.copy(TESSDATA / "eng.traineddata", outside / "eng.traineddata")
    found = await recognized(outside)
    assert isinstance(found, HostFailure), found
    assert found.code == "unsupported"
