"""Tesseract OCR of PDF pages and regions in the worker (D-G03, PC-047)."""

from __future__ import annotations

import io
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pdf_fixtures as pdfs
import pymupdf
import pytest
from PIL import Image

from grenslan.extraction.host import handle
from grenslan.extraction.ocr import TESSDATA_DIRECTORIES, OcrWord, blocks, recognize, tessdata_directory
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Document, HostFailure, parse_frame

TESSDATA = tessdata_directory(["eng"])
pytestmark = [
    pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed"),
    pytest.mark.skipif(TESSDATA is None, reason=f"no English Tesseract data in {TESSDATA_DIRECTORIES}"),
]


def recognized(body: bytes, **header: object) -> Document | HostFailure:
    request: dict[str, object] = {
        "operation": "ocr",
        "media_type": "application/pdf",
        "max_items": 1000,
        "max_output": 1 << 20,
        "pages": [1],
        "languages": ["eng"],
        "tessdata": str(TESSDATA),
        **header,
    }
    reply, attachments = handle(request, body)
    found = parse_frame(encode_reply(reply, attachments), max_items=1000)
    assert isinstance(found, Document | HostFailure), found
    return found


def text_of(document: Document) -> str:
    return " ".join(" ".join(block.text for block in document.blocks).split())


@pytest.mark.gate("D-G03")
def test_scanned_300_reads_within_two_percent() -> None:
    found = recognized(pdfs.scanned(300))
    assert isinstance(found, Document), found
    error = pdfs.character_error_rate(text_of(found), " ".join(pdfs.SCANNED_TEXT.split()))
    assert error <= 0.02, (error, text_of(found))


def test_degraded_scans_are_measured(record_property: Callable[[str, object], None]) -> None:
    found = recognized(pdfs.scanned(150))
    assert isinstance(found, Document), found
    error = pdfs.character_error_rate(text_of(found), " ".join(pdfs.SCANNED_TEXT.split()))
    record_property("scanned_150_cer", round(error, 4))
    assert 0 <= error <= 1


def test_ocr_blocks_are_uncertain_and_scored() -> None:
    found = recognized(pdfs.scanned(300))
    assert isinstance(found, Document), found
    assert found.blocks
    for block in found.blocks:
        assert (block.source, block.uncertain, block.page) == ("ocr", True, 1)
        assert block.confidence is not None
        assert 0 < block.confidence <= 1
        assert block.region is not None
        x, y, width, height = block.region
        assert x >= 0
        assert y >= 0
        assert x + width <= 612.5
        assert y + height <= 792.5


def test_a_region_is_recognized_alone() -> None:
    whole = recognized(pdfs.scanned(300))
    assert isinstance(whole, Document), whole
    first = whole.blocks[0]
    assert first.region is not None
    x, y, width, _ = first.region
    found = recognized(pdfs.scanned(300), region=[x, y, width, 22.0])
    assert isinstance(found, Document), found
    text = text_of(found)
    assert "scanned" in text
    assert "1,250.00" not in text
    for block in found.blocks:
        assert block.region is not None
        assert block.region[1] >= y - 1


def test_blocks_scale_pixel_boxes_to_points_and_keep_reading_order() -> None:
    words = [
        OcrWord("second", (100, 300, 200, 330), 80.0, block=1, line=0),
        OcrWord("First", (100, 100, 180, 130), 90.0, block=0, line=0),
        OcrWord("line", (190, 100, 240, 130), 70.0, block=0, line=0),
        OcrWord("next", (100, 140, 160, 170), 60.0, block=0, line=1),
    ]
    found = blocks(words, scale=72 / 300, origin=(10.0, 20.0))
    assert [block.text for block in found] == ["First line\nnext", "second"]
    assert found[0].confidence == pytest.approx(220 / 300, abs=1e-4)
    assert found[0].region == pytest.approx((10 + 24.0, 20 + 24.0, 33.6, 16.8))


@pytest.mark.parametrize("language", ["../eng", "eng\x00", "", "e/ng"])
def test_a_language_that_is_not_a_code_is_refused(language: str) -> None:
    found = recognized(pdfs.scanned(300), languages=[language])
    assert isinstance(found, HostFailure)
    assert found.code == "malformed"


def test_in_process_ocr_matches_the_tesseract_program_on_tables(tmp_path: Path) -> None:
    """The table fixture, scanned at 150 dpi with skew, reads cell for cell as the ``tesseract`` program reads it.

    The program is only a reference here, run on the host outside the worker; it is not part of Grenslan.
    """
    assert TESSDATA is not None
    program = shutil.which("tesseract")
    if program is None:
        pytest.skip("the tesseract program is not installed")
    page = pymupdf.open(stream=pdfs.table_symbols())[0]
    scan = tmp_path / "table.png"
    Image.open(io.BytesIO(pdfs.scan_page(page, 150, skew=1.5, noise=0.003, quality=50))).save(scan, dpi=(150, 150))
    with Image.open(scan) as image:
        image.load()
        words = recognize(image, ["eng"], tessdata=TESSDATA, dpi=150)
    reference = subprocess.run(  # noqa: S603 - a fixed reference program on a file this test wrote
        [program, str(scan), "stdout", "--psm", "3", "--dpi", "150", "--tessdata-dir", str(TESSDATA), "-l", "eng"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.split()
    cells = [cell for row in pdfs.TABLE_ROWS for cell in row if cell]
    found = [word.text for word in words]
    for cell in cells:
        for word in cell.split():
            assert (word in found) == (word in reference), word
    assert found[: len(reference)][:20] == reference[:20]
