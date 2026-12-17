"""Images embedded in PDF pages, extracted in the worker (TC-030)."""

from __future__ import annotations

import io

import pdf_fixtures as pdfs
import pytest
from PIL import Image

from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import HostFailure, Media, parse_frame

pytestmark = pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed")


def media(body: bytes, **header: object) -> Media:
    request: dict[str, object] = {
        "operation": "media",
        "media_type": "application/pdf",
        "max_items": 100,
        "max_pixels": 50_000_000,
        **header,
    }
    reply, attachments = handle(request, body)
    found = parse_frame(encode_reply(reply, attachments), max_items=100)
    assert isinstance(found, Media), found
    return found


def test_each_image_is_extracted_once() -> None:
    found = media(pdfs.image_heavy())
    assert [image.page for image in found.images] == [1, 1, 2]
    assert [attachment.media_type for attachment in found.attachments] == ["image/png", "image/jpeg", "image/png"]
    with Image.open(io.BytesIO(found.attachments[2].data)) as picture:
        assert picture.size == (2000, 1500)
    assert found.following is None


def test_media_carry_page_and_placement() -> None:
    found = media(pdfs.image_heavy(), pages=[2])
    assert [(image.page, image.region) for image in found.images] == [
        (2, (72.0, 80.0, 120.0, 80.0)),
        (2, (72.0, 200.0, 400.0, 300.0)),
    ]
    assert all(image.name for image in found.images)


def test_an_image_over_max_pixels_is_listed_not_extracted() -> None:
    found = media(pdfs.image_heavy(), max_pixels=100_000)
    assert [image.page for image in found.images] == [1, 1]
    assert [(item.page, item.region) for item in found.oversized] == [(2, (72.0, 200.0, 400.0, 300.0))]


def test_media_types_filter() -> None:
    found = media(pdfs.image_heavy(), media_types=["image/jpeg"])
    assert [attachment.media_type for attachment in found.attachments] == ["image/jpeg"]


def test_media_continue_past_max_items() -> None:
    first = media(pdfs.image_heavy(), max_items=2)
    assert len(first.images) == 2
    assert first.following == 2
    rest = media(pdfs.image_heavy(), max_items=2, start=2)
    assert [image.page for image in rest.images] == [2]
    assert rest.following is None


def test_media_of_a_page_outside_the_document_is_refused() -> None:
    reply, _ = handle(
        {"operation": "media", "media_type": "application/pdf", "max_items": 10, "pages": [9]}, pdfs.image_heavy()
    )
    found = parse_frame(encode_reply(reply, []), max_items=10)
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"
