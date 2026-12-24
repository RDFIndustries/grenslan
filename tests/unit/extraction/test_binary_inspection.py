"""Inspection of PDF, image and Office content: counts, metadata and image facts, within limits (gate D-G02)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable

import binary_fixtures as fixtures
import image_fixtures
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


def test_svg_is_inspected() -> None:
    found = inspect(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>', "image/svg+xml")
    assert isinstance(found, Inspected)
    assert found.format == "svg"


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


def test_a_page_tree_pointing_at_missing_pages_is_malformed() -> None:
    found = inspect(fixtures.pdf_with_missing_pages(), "application/pdf")
    assert isinstance(found, HostFailure)
    assert found.code == "malformed"


def test_a_pdf_without_pages_is_malformed() -> None:
    found = inspect(fixtures.pdf_without_pages(), "application/pdf")
    assert isinstance(found, HostFailure)
    assert found.code == "malformed"


def test_a_repaired_pdf_says_so() -> None:
    whole = fixtures.pdf(2)
    damaged = whole.replace(b"startxref", b"startxrex")
    found = inspected(damaged, "application/pdf")
    assert found.counts == {"pages": 2}
    assert found.repaired is True
    assert inspected(whole, "application/pdf").repaired is False


def test_a_jpeg_with_a_second_picture_is_a_jpeg() -> None:
    found = inspected(fixtures.mpo_jpeg(), "image/jpeg")
    assert (found.format, found.counts) == ("jpeg", {"frames": 2})


@pytest.mark.parametrize(
    ("package", "main_part", "content_type", "expected"),
    [
        (
            fixtures.docx_file,
            "/word/document.xml",
            "application/vnd.ms-word.document.macroEnabled.main+xml",
            "docx",
        ),
        (fixtures.xlsx_file, "/xl/workbook.xml", "application/vnd.ms-excel.sheet.macroEnabled.main+xml", "xlsx"),
        (
            fixtures.pptx_file,
            "/ppt/presentation.xml",
            "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
            "pptx",
        ),
    ],
)
def test_macro_enabled_office_files_are_inspected(
    package: Callable[[], bytes], main_part: str, content_type: str, expected: str
) -> None:
    found = inspected(fixtures.macro_enabled(package(), main_part, content_type))
    assert found.format == expected
    assert found.metadata.get("title")


def test_a_multipage_tiff_counts_its_pages() -> None:
    assert inspected(fixtures.multipage_tiff(3)).counts == {"frames": 3}


@pytest.mark.parametrize(
    "data",
    [fixtures.truncated(fixtures.multipage_tiff(3), 0.5), fixtures.truncated(fixtures.multipage_tiff(3), 0.3)],
)
def test_a_truncated_tiff_is_malformed_with_a_reason(data: bytes) -> None:
    found = inspect(data, "image/tiff")
    assert isinstance(found, HostFailure)
    assert found.code == "malformed"
    assert "the parser failed" not in found.message


def test_a_damaged_office_part_is_malformed_with_a_reason() -> None:
    source = zipfile.ZipFile(io.BytesIO(fixtures.docx_file()))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        for info in source.infolist():
            data = source.read(info)
            output.writestr(info, b"<w:document" if info.filename == "docProps/core.xml" else data)
    found = inspect(buffer.getvalue())
    assert isinstance(found, HostFailure)
    assert found.code == "malformed"
    assert "the parser failed" not in found.message


def test_a_selection_is_refused_until_a_processor_uses_it() -> None:
    reply, _ = handle(
        {"operation": "inspect", "media_type": "application/pdf", "selection": {"pages": [1]}}, fixtures.pdf(1)
    )
    found = parse_frame(encode_reply(reply, []), max_items=10)
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"


def test_an_inspection_listing_more_metadata_than_max_items_is_refused() -> None:
    from grenslan.extraction.protocol import ProtocolViolation

    reply, _ = handle({"operation": "inspect", "media_type": "image/png"}, image_fixtures.png("RGB"))
    image = reply.get("image")
    assert isinstance(image, dict), reply
    image["metadata"] = [{"name": f"Tag{index}", "value": "x"} for index in range(11)]
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(reply, []), max_items=10)


def test_office_inspection_lists_sheets_slides_and_sections() -> None:
    workbook = inspected(fixtures.xlsx_rich())
    assert workbook.office is not None
    assert workbook.office["sheets"] == [
        {"name": "Sales", "hidden": False, "dimension": "A1:D9"},
        {"name": "Hidden", "hidden": True, "dimension": "A1:A1"},
    ]
    assert workbook.office["named_ranges"] == [{"name": "Total", "sheet": "Sales", "cells": "B4"}]
    deck = inspected(fixtures.pptx_rich())
    assert deck.office is not None
    assert deck.office["slides"] == [
        {"number": 1, "title": "Plan", "hidden": False},
        {"number": 2, "title": "Secret", "hidden": True},
    ]
    document = inspected(fixtures.docx_rich())
    assert document.office is not None
    assert document.office["sections"][0] == {"level": 1, "title": "Annual plan"}  # type: ignore[index]
    assert (document.office["comments"], document.office["tracked_changes"]) == (1, True)


def test_inert_content_is_counted_never_opened() -> None:
    found = inspected(fixtures.office_with_inert_content())
    assert found.office is not None
    assert found.office["inert"] == {
        "macros": 1,
        "ole_objects": 1,
        "activex": 1,
        "external_links": 1,
        "data_connections": 1,
        "embedded_fonts": 1,
    }


def test_an_office_listing_past_the_item_limit_is_cut() -> None:
    import openpyxl
    from openpyxl.workbook.defined_name import DefinedName

    workbook = openpyxl.Workbook()
    for number in range(50):
        workbook.defined_names[f"Name{number}"] = DefinedName(f"Name{number}", attr_text=f"Sheet!$A${number + 1}")
    buffer = io.BytesIO()
    workbook.save(buffer)
    found = inspected(buffer.getvalue(), max_items=30)
    assert found.office is not None
    assert len(found.office["named_ranges"]) == 30  # type: ignore[arg-type]
    assert found.listing_truncated is True


def test_an_office_inspection_runs_the_doctype_guard() -> None:
    found = inspect(fixtures.with_doctype(fixtures.xlsx_file(), "docProps/app.xml"))
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"
