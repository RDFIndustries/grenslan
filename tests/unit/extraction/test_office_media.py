"""Images placed in Office files, extracted in the parser worker: in reference order, each named by its object."""

from __future__ import annotations

import io

import pytest
from binary_fixtures import docx_with_images, pptx_rich, with_doctype, xlsx_file
from PIL import Image

from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import HostFailure, Media, parse_frame


def media(body: bytes, **header: object) -> Media | HostFailure:
    request: dict[str, object] = {
        "operation": "media",
        "media_type": "",
        "max_items": 100,
        "max_pixels": 50_000_000,
        "max_expansion": 64 << 20,
        **header,
    }
    reply, attachments = handle(request, body)
    found = parse_frame(encode_reply(reply, attachments), max_items=100)
    assert isinstance(found, Media | HostFailure)
    return found


def extracted(body: bytes, **header: object) -> Media:
    found = media(body, **header)
    assert isinstance(found, Media), found
    return found


def test_pptx_media_names_slide_and_object() -> None:
    found = extracted(pptx_rich())
    (picture,) = found.images
    assert picture.slide == 1
    assert picture.page is None
    assert str(picture.object).startswith("Picture ")
    assert found.attachments[0].media_type == "image/png"


def test_docx_media_in_reference_order() -> None:
    found = extracted(docx_with_images())
    assert [attachment.media_type for attachment in found.attachments] == ["image/png", "image/jpeg"]
    assert all(image.object and image.slide is None and image.sheet is None for image in found.images)
    with Image.open(io.BytesIO(found.attachments[0].data)) as picture:
        assert picture.size == (64, 48)


def test_an_oversized_embedded_image_is_listed_not_extracted() -> None:
    found = extracted(docx_with_images())
    assert len(found.oversized) == 1
    assert found.oversized[0].object


def test_a_linked_image_is_listed_not_fetched() -> None:
    assert extracted(docx_with_images()).external == ("https://example.invalid/x.png",)


def test_media_resumes_from_its_index() -> None:
    first = extracted(docx_with_images())
    assert first.following is None
    rest = extracted(docx_with_images(), start=1)
    assert [attachment.media_type for attachment in rest.attachments] == ["image/jpeg"]


def test_a_slide_selection_limits_the_images() -> None:
    assert extracted(pptx_rich(), slides=[2]).images == ()


def test_a_workbook_without_pictures_has_none() -> None:
    assert extracted(xlsx_file(), sheet="Sheet 1").images == ()


def test_office_media_runs_the_doctype_guard_first() -> None:
    found = media(with_doctype(pptx_rich(), "ppt/presentation.xml"))
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"


@pytest.mark.parametrize("slides", [[0], ["1"]])
def test_a_malformed_slide_selection_is_refused(slides: list[object]) -> None:
    found = media(pptx_rich(), slides=slides)
    assert isinstance(found, HostFailure)


def test_media_of_content_that_is_neither_pdf_nor_office_is_unsupported() -> None:
    from binary_fixtures import image

    found = media(image("PNG"))
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"
