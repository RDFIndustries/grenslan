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


def _drawn(text: str, size: tuple[int, int] = (800, 200), at: tuple[int, int] = (40, 70)) -> Image.Image:
    from PIL import ImageDraw, ImageFont

    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text(at, text, fill="black", font=ImageFont.truetype(str(pdfs.FONT_FILE), 48))
    return image


def _encoded(image: Image.Image, format: str = "PNG", **params: object) -> bytes:
    out = io.BytesIO()
    image.save(out, format=format, **params)
    return out.getvalue()


def recognized_image(body: bytes, format: str, **header: object) -> Document | HostFailure:
    fields: dict[str, object] = {"frames": [1], "max_pixels": 50_000_000, **header}
    return recognized(body, media_type=f"image/{format}", format=format, pages=None, **fields)


def test_image_text_is_recognized_with_pixel_regions() -> None:
    found = recognized_image(_encoded(_drawn("Invoice 2048")), "png")
    assert isinstance(found, Document), found
    assert "2048" in text_of(found)
    for block in found.blocks:
        assert block.page == 1
        assert block.region is not None
        x, y, width, height = block.region
        assert x >= 0
        assert y >= 0
        assert x + width <= 800
        assert y + height <= 200


def test_exif_rotated_image_is_read_upright() -> None:
    stored = _drawn("Invoice 2048").transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[0x0112] = 6
    found = recognized_image(_encoded(stored, "JPEG", exif=exif.tobytes(), quality=95), "jpeg")
    assert isinstance(found, Document), found
    assert "2048" in text_of(found)


def test_second_frame_of_tiff() -> None:
    first, second = _drawn("Alpha page"), _drawn("Second 7311")
    body = _encoded(first, "TIFF", save_all=True, append_images=[second])
    found = recognized_image(body, "tiff", frames=[2])
    assert isinstance(found, Document), found
    assert "7311" in text_of(found)
    assert {block.page for block in found.blocks} == {2}


def test_normalized_region() -> None:
    image = Image.new("RGB", (1200, 200), "white")
    image.paste(_drawn("Left 1111", (600, 200)), (0, 0))
    image.paste(_drawn("Right 2222", (600, 200)), (600, 0))
    found = recognized_image(_encoded(image), "png", region=["normalized", 0.5, 0.0, 0.5, 1.0])
    assert isinstance(found, Document), found
    assert "2222" in text_of(found)
    assert "1111" not in text_of(found)
    assert all(block.region is not None and block.region[0] >= 600 for block in found.blocks)


def test_styled_svg_ocr_has_note() -> None:
    from grenslan.extraction.svg import STYLESHEETS_NOT_APPLIED

    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="100"><style>text{fill:black}</style>'
        b'<rect width="400" height="100" fill="white"/>'
        b'<text x="10" y="60" font-size="40" font-family="DejaVu Sans">Gauge 3355</text></svg>'
    )
    found = recognized_image(svg, "svg")
    assert isinstance(found, Document), found
    assert "3355" in text_of(found)
    assert found.notes == (STYLESHEETS_NOT_APPLIED,)


def test_a_frame_beyond_the_image_is_invalid() -> None:
    found = recognized_image(_encoded(_drawn("x")), "png", frames=[2])
    assert isinstance(found, HostFailure)
    assert found.code == "invalid"


def test_a_frame_of_another_size_is_read_whole() -> None:
    landscape = _drawn("Alpha page", (1600, 400))
    portrait = Image.new("RGB", (800, 1600), "white")
    portrait.paste(_drawn("Lower 5150", (800, 200)), (0, 1300))
    body = _encoded(landscape, "TIFF", save_all=True, append_images=[portrait])
    found = recognized_image(body, "tiff", frames=[2])
    assert isinstance(found, Document), found
    assert "5150" in text_of(found)
    for block in found.blocks:
        assert block.region is not None
        x, y, width, height = block.region
        assert y > 1200
        assert x + width <= 800
        assert y + height <= 1600


def _pages(*pages: tuple[Image.Image, int]) -> bytes:
    """A multi-page TIFF whose pages each carry their own EXIF Orientation tag."""
    from PIL import TiffImagePlugin

    out = io.BytesIO()
    with TiffImagePlugin.AppendingTiffWriter(out, new=True) as writer:
        for image, orientation in pages:
            image.save(writer, "TIFF", tiffinfo={0x0112: orientation})
            writer.newFrame()
    return out.getvalue()


def test_each_frame_is_turned_by_its_own_orientation() -> None:
    turned = _drawn("Turned 1234").transpose(Image.Transpose.ROTATE_90)
    body = _pages((turned, 6), (_drawn("Plain 9876"), 1))
    found = recognized_image(body, "tiff", frames=[2])
    assert isinstance(found, Document), found
    assert "9876" in text_of(found)
    for block in found.blocks:
        assert block.region is not None
        x, y, width, height = block.region
        assert width > height
        assert x + width <= 800
        assert y + height <= 200
