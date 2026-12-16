"""Inspection of PDF, image and Office content: counts, metadata and image facts, within limits (gate D-G02)."""

from __future__ import annotations

import binary_fixtures as fixtures
import pytest

from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import HostFailure, Inspected, parse_frame

pytestmark = pytest.mark.gate("D-G02")


def inspect(body: bytes, media_type: str = "", **limits: int) -> Inspected | HostFailure:
    header: dict[str, object] = {
        "operation": "inspect",
        "media_type": media_type,
        "max_items": 1000,
        "max_pixels": 50_000_000,
        "max_expansion": 64 << 20,
        "max_output": 1 << 20,
        **limits,
    }
    reply, attachments = handle(header, body)
    found = parse_frame(encode_reply(reply, attachments), max_items=1000)
    assert isinstance(found, Inspected | HostFailure)
    return found


def inspected(body: bytes, media_type: str = "", **limits: int) -> Inspected:
    found = inspect(body, media_type, **limits)
    assert isinstance(found, Inspected), found
    return found


def test_pdf_page_count_and_metadata() -> None:
    found = inspected(fixtures.pdf(3), "application/pdf")
    assert found.format == "pdf"
    assert found.counts == {"pages": 3}
    assert found.metadata == {"title": "Report", "author": "A. Writer", "language": "en"}
    assert found.encrypted is False
    assert found.image is None


def test_encrypted_and_broken_pdfs_are_explicit() -> None:
    encrypted = inspect(fixtures.encrypted_pdf(), "application/pdf")
    assert encrypted == HostFailure("unsupported", "the PDF is encrypted and needs a password")
    broken = inspect(b"%PDF-1.7\n" + b"\x00garbage" * 50, "application/pdf")
    assert isinstance(broken, HostFailure)
    assert broken.code == "malformed"


@pytest.mark.parametrize(
    ("format", "expected", "mode"),
    [("PNG", "png", "RGB"), ("JPEG", "jpeg", "RGB"), ("WEBP", "webp", "RGB"), ("TIFF", "tiff", "RGB")],
)
def test_png_jpeg_webp_tiff_dimensions(format: str, expected: str, mode: str) -> None:
    found = inspected(fixtures.image(format, (64, 48)))
    assert found.format == expected
    assert found.image is not None
    assert (found.image["width"], found.image["height"], found.image["mode"]) == (64, 48, mode)
    assert found.counts == {"frames": 1}


def test_dpi_is_reported_where_the_file_states_it() -> None:
    found = inspected(fixtures.image("PNG", dpi=300))
    assert found.image is not None
    assert round(float(found.image["dpi_x"])) == 300  # type: ignore[arg-type]


def test_animated_gif_frame_count() -> None:
    found = inspected(fixtures.animated_gif(3))
    assert (found.format, found.counts) == ("gif", {"frames": 3})


def test_pixel_bomb_is_a_resource_limit() -> None:
    found = inspect(fixtures.pixel_bomb(), "image/png", max_pixels=50_000_000)
    assert isinstance(found, HostFailure)
    assert found.code == "limit"


def test_svg_is_not_inspected_yet() -> None:
    found = inspect(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>', "image/svg+xml")
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"


def test_office_counts_and_core_properties() -> None:
    document = inspected(fixtures.docx_file(title="Memo", author="B. Author"))
    assert (document.format, document.metadata, document.counts) == (
        "docx",
        {"title": "Memo", "author": "B. Author"},
        {},
    )
    workbook = inspected(fixtures.xlsx_file(sheets=3, title="Budget"))
    assert (workbook.format, workbook.counts, workbook.metadata["title"]) == ("xlsx", {"sheets": 3}, "Budget")
    deck = inspected(fixtures.pptx_file(slides=2, title="Deck"))
    assert (deck.format, deck.counts, deck.metadata["title"]) == ("pptx", {"slides": 2}, "Deck")


def test_office_with_external_link_is_inspected_without_following_it() -> None:
    found = inspected(fixtures.with_external_link(fixtures.xlsx_file()))
    assert (found.format, found.counts) == ("xlsx", {"sheets": 2})


def test_office_with_too_many_entries_is_a_limit() -> None:
    found = inspect(fixtures.zip_bomb_docx(entries=200), max_items=100)
    assert isinstance(found, HostFailure)
    assert found.code == "limit"


def test_office_that_expands_past_the_limit_is_a_limit() -> None:
    found = inspect(fixtures.zip_bomb_docx(expanded_bytes=8 << 20), max_expansion=4 << 20)
    assert isinstance(found, HostFailure)
    assert found.code == "limit"


def test_other_zip_is_unsupported() -> None:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "hello")
    found = inspect(buffer.getvalue(), "application/zip")
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"


def test_text_content_is_not_inspected() -> None:
    found = inspect(b"plain words", "text/plain")
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"
