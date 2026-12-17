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


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, "PNG")
    return buffer.getvalue()


def _deck_with_a_hidden_picture() -> bytes:
    import pptx
    from pptx.util import Inches

    presentation = pptx.Presentation()
    for _ in range(2):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.shapes.add_picture(io.BytesIO(_png()), Inches(1), Inches(1))
    presentation.slides[1]._element.set("show", "0")
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _workbook_with_a_hidden_picture() -> bytes:
    import openpyxl
    from openpyxl.drawing.image import Image as Picture

    workbook = openpyxl.Workbook()
    workbook.active.title = "Shown"
    workbook.active.add_image(Picture(io.BytesIO(_png())), "A1")
    hidden = workbook.create_sheet("Back")
    hidden.add_image(Picture(io.BytesIO(_png())), "A1")
    hidden.sheet_state = "hidden"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_a_hidden_slides_pictures_are_left_out_and_named() -> None:
    found = extracted(_deck_with_a_hidden_picture(), media_type="pptx")
    assert [image.slide for image in found.images] == [1]
    assert any("slide 2" in note and "hidden" in note for note in found.notes)


def test_a_hidden_slide_named_is_read_and_marked() -> None:
    found = extracted(_deck_with_a_hidden_picture(), media_type="pptx", slides=[2])
    assert [image.slide for image in found.images] == [2]
    assert any("slide 2" in note and "hidden" in note for note in found.notes)


def test_a_hidden_sheets_pictures_are_left_out_and_named() -> None:
    found = extracted(_workbook_with_a_hidden_picture(), media_type="xlsx")
    assert [image.sheet for image in found.images] == ["Shown"]
    assert any("Back" in note and "hidden" in note for note in found.notes)


def test_a_hidden_sheet_named_is_read_and_marked() -> None:
    found = extracted(_workbook_with_a_hidden_picture(), media_type="xlsx", sheet="Back")
    assert [image.sheet for image in found.images] == ["Back"]
    assert any("Back" in note and "hidden" in note for note in found.notes)
