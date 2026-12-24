"""Docling's layout with the PDF's own characters, and Tesseract where a page has none, in the confined
``layout`` worker (D-G03)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pdf_fixtures as pdfs
import pytest

from grenslan.extraction.layout_models import verify
from grenslan.extraction.layout_pool import LayoutPool, LayoutSettings
from grenslan.extraction.ocr import tessdata_directory
from grenslan.extraction.replies import Document, parse_frame
from grenslan.extraction.worker import WorkerLimits
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

MODELS = Path(__file__).parents[3] / ".cache" / "grenslan-models"
LIMITS = WorkerLimits(
    memory_bytes=3 << 30,
    cpu_seconds=120,
    output_bytes=4 << 20,
    input_bytes=1 << 24,
    recursion=100,
    items=4000,
    temp_bytes=64 << 20,
)
pytestmark = [
    pytest.mark.slow,
    pytest.mark.gate("D-G03"),
    pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed"),
]


class Never:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


@pytest.fixture
async def layout() -> AsyncIterator[LayoutPool]:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")
    if not MODELS.is_dir() or verify(MODELS):
        pytest.skip("the pinned models are not fetched: scripts/fetch_layout_models.py .cache/grenslan-models")
    tessdata = tessdata_directory(["eng"])
    if tessdata is None:
        pytest.skip("BLOCKED: English Tesseract data is not installed")
    pool = LayoutPool(LayoutSettings(models_path=str(MODELS)), LIMITS, languages=["eng"], tessdata=str(tessdata))
    yield pool
    await pool.close()


async def read(pool: LayoutPool, body: bytes, pages: list[int]) -> Document:
    frame = await pool.convert(
        body,
        {"pages": pages, "max_items": 4000},
        deadline_monotonic=time.monotonic() + 300,
        cancellation=Never(),
    )
    found = parse_frame(frame, max_items=4000)
    assert isinstance(found, Document), found
    return found


def table_text(document: Document) -> dict[tuple[int, int], tuple[str, int, int, bool]]:
    assert len(document.tables) == 1, document.tables
    return {
        (cell.row, cell.column): (cell.text, cell.row_span, cell.column_span, cell.uncertain)
        for cell in document.tables[0].cells
    }


async def test_layout_reads_two_columns_in_order(layout: LayoutPool) -> None:
    found = await read(layout, pdfs.native_two_column(), [1])
    text = "\n".join(block.text for block in found.blocks)
    assert found.blocks[0].kind == "heading"
    assert found.blocks[0].text == "Heading of page 1"
    assert text.index("Left column") < text.index("Right column")
    assert "4.7 kΩ ± 5 %" in text
    assert all(block.source == "native" for block in found.blocks)


async def test_layout_keeps_the_pdfs_own_characters(layout: LayoutPool) -> None:
    found = await read(layout, pdfs.table_symbols(), [1])
    symbols = next(block for block in found.blocks if "E = mc²" in block.text)
    assert symbols.text == pdfs.SYMBOL_LINE
    cells = table_text(found)
    assert cells[(4, 3)][0] == "\u221240.0"


async def test_layout_keeps_merged_cells(layout: LayoutPool) -> None:
    """Column spans are kept. TableFormer reads "Region" as one row, not two, and leaves the cell below it
    out: the reply says only what the model found, and invents no cell there."""
    cells = table_text(await read(layout, pdfs.table_merged(), [1]))
    assert cells[(1, 2)][:3] == ("Q1", 1, 2)
    assert cells[(1, 4)][:3] == ("Q2", 1, 2)
    assert cells[(1, 1)][0] == "Region"
    assert (2, 1) not in cells
    assert cells[(3, 3)][0] == "1,450.5"
    assert (4, 4) not in cells


async def test_layout_borderless_table_is_exact(layout: LayoutPool) -> None:
    cells = table_text(await read(layout, pdfs.table_borderless(), [1]))
    for row, values in enumerate(pdfs.BORDERLESS_ROWS, start=1):
        for column, value in enumerate(values, start=1):
            if value:
                assert cells[(row, column)][0] == value, (row, column)


async def test_mixed_page_separates_native_and_ocr(layout: LayoutPool) -> None:
    found = await read(layout, pdfs.mixed(), [1, 2])
    first = [block for block in found.blocks if block.page == 1]
    second = [block for block in found.blocks if block.page == 2]
    assert first
    assert all(block.source == "native" for block in first)
    assert " ".join(" ".join(block.text.split()) for block in first) == pdfs.MIXED_NATIVE
    assert second
    assert all(block.source == "ocr" and block.uncertain for block in second)
    assert all(block.confidence is not None and 0 < block.confidence <= 1 for block in second)
    recognized = " ".join(" ".join(block.text.split()) for block in second)
    assert pdfs.character_error_rate(recognized, pdfs.SCANNED_TEXT) <= 0.02


async def test_scanned_columns_read_within_six_percent(layout: LayoutPool, record_property: object) -> None:
    found = await read(layout, pdfs.scanned_columns(), [1])
    recognized = " ".join(" ".join(block.text.split()) for block in found.blocks)
    expected = " ".join(["Heading of page 1", " ".join(pdfs.LEFT.split()), " ".join(pdfs.RIGHT.split())])
    rate = pdfs.character_error_rate(recognized, expected)
    record_property("scanned_columns_cer", round(rate, 4))  # type: ignore[operator]
    print(f"scanned two-column CER {rate:.4f}")
    assert rate <= 0.06
