"""PDF rendering in the worker, and the batch check of images a worker produced (TC-030)."""

from __future__ import annotations

import io

import pdf_fixtures as pdfs
import pytest
from PIL import Image

from grenslan.extraction.document import LimitExceeded
from grenslan.extraction.host import handle
from grenslan.extraction.pdf import effective_dpi
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Checked, HostFailure, Rendered, parse_frame

pytestmark = pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed")


def rendered(body: bytes, **header: object) -> Rendered | HostFailure:
    request: dict[str, object] = {
        "operation": "render",
        "media_type": "application/pdf",
        "max_items": 100,
        "max_pixels": 50_000_000,
        "dpi": 72,
        "image_format": "png",
        **header,
    }
    reply, attachments = handle(request, body)
    found = parse_frame(encode_reply(reply, attachments), max_items=100)
    assert isinstance(found, Rendered | HostFailure), found
    return found


def checked(images: list[tuple[bytes, str]], max_pixels: int = 50_000_000) -> Checked:
    header: dict[str, object] = {
        "operation": "check",
        "media_type": "application/octet-stream",
        "max_pixels": max_pixels,
        "images": [{"size": len(data), "media_type": media_type} for data, media_type in images],
    }
    reply, attachments = handle(header, b"".join(data for data, _ in images))
    found = parse_frame(encode_reply(reply, attachments), max_items=100)
    assert isinstance(found, Checked), found
    return found


def test_effective_dpi_is_the_largest_that_fits() -> None:
    assert effective_dpi((595.0, 842.0), 150, 50_000_000, None, None) == 150
    # 595 x 842 points at 72 dpi is 595 x 842 pixels: 500,990 pixels.
    assert effective_dpi((595.0, 842.0), 300, 500_990, None, None) == 72
    assert effective_dpi((595.0, 842.0), 300, 50_000_000, 100, None) == 12
    assert effective_dpi((595.0, 842.0), 300, 50_000_000, None, 842) == 72
    assert effective_dpi((595.0, 842.0), 5, 108, None, None) == 1
    with pytest.raises(LimitExceeded):
        effective_dpi((595.0, 842.0), 5, 1, None, None)


@pytest.mark.gate("D-G05")
def test_render_lowers_dpi_to_fit_the_pixel_bound() -> None:
    found = rendered(pdfs.native_two_column(), pages=[1], dpi=300, max_pixels=600_000)
    assert isinstance(found, Rendered)
    (image,) = found.images
    assert image.dpi < 300
    assert image.width * image.height <= 600_000
    with Image.open(io.BytesIO(found.attachments[0].data)) as picture:
        assert picture.size == (image.width, image.height)


@pytest.mark.gate("D-G03")
def test_a_region_renders_only_that_region() -> None:
    found = rendered(pdfs.native_two_column(), pages=[1, 2], region=[72.0, 72.0, 100.0, 50.0])
    assert isinstance(found, Rendered)
    assert [(image.page, image.width, image.height) for image in found.images] == [(1, 100, 50), (2, 100, 50)]
    assert found.images[0].region == (72.0, 72.0, 100.0, 50.0)


def test_a_render_names_its_page_region_and_dpi() -> None:
    found = rendered(pdfs.native_two_column(), pages=[2], dpi=100)
    assert isinstance(found, Rendered)
    (image,) = found.images
    assert image.page == 2
    assert image.dpi == 100
    assert image.region[2] == pytest.approx(595, abs=1)
    assert found.attachments[0].media_type == "image/png"


def test_webp_and_jpeg_are_offered() -> None:
    for format, media_type in (("jpeg", "image/jpeg"), ("webp", "image/webp")):
        found = rendered(pdfs.native_two_column(), pages=[1], image_format=format)
        assert isinstance(found, Rendered)
        assert found.attachments[0].media_type == media_type


def test_pages_outside_the_document_and_regions_off_the_page_are_refused() -> None:
    beyond = rendered(pdfs.native_two_column(), pages=[9])
    assert isinstance(beyond, HostFailure)
    assert beyond.code == "unsupported"
    off = rendered(pdfs.native_two_column(), pages=[1], region=[5000.0, 5000.0, 10.0, 10.0])
    assert isinstance(off, HostFailure)
    assert off.code == "unsupported"


def test_the_check_reports_each_images_real_format_and_size() -> None:
    png = rendered(pdfs.native_two_column(), pages=[1])
    jpeg = rendered(pdfs.native_two_column(), pages=[1], image_format="jpeg")
    assert isinstance(png, Rendered)
    assert isinstance(jpeg, Rendered)
    found = checked(
        [(png.attachments[0].data, "image/png"), (jpeg.attachments[0].data, "image/png"), (b"junk", "image/png")]
    )
    first, second, third = found.images
    assert (first.media_type, first.width, first.height) == ("image/png", png.images[0].width, png.images[0].height)
    assert second.media_type == "image/jpeg"
    assert third.media_type is None
    over = checked([(png.attachments[0].data, "image/png")], max_pixels=10)
    assert over.images[0].media_type is None


def test_a_bound_no_dpi_meets_is_refused() -> None:
    """A width bound below the region's size at 1 dpi cannot be met: the render is refused, never larger."""
    found = rendered(pdfs.native_two_column(), pages=[1], max_width=5)
    assert isinstance(found, HostFailure)
    assert found.code == "limit"
