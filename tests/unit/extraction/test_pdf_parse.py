"""Reading PDF pages natively in the parser worker: reading order, exact characters, tables and limits."""

# ruff: noqa: RUF001 - the minus sign and Greek letters are the technical characters under test

from __future__ import annotations

import json
import time

import pdf_fixtures as pdfs
import pytest

from grenslan.extraction import host
from grenslan.extraction.pdf import page_kind, unmapped
from grenslan.extraction.replies import Document, HostFailure, parse_reply

pytestmark = pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed")


def parse(body: bytes, pages: list[int], **header: object) -> Document | HostFailure:
    request: dict[str, object] = {
        "operation": "parse",
        "media_type": "application/pdf",
        "pages": pages,
        "method": "native",
        "max_items": 1000,
        "max_output": 1 << 20,
        "max_expansion": 64 << 20,
        **header,
    }
    reply, attachments = host.handle(request, body)
    assert attachments == []
    parsed = parse_reply(json.dumps(reply).encode(), max_items=1000)
    assert isinstance(parsed, Document | HostFailure)
    return parsed


def text_of(document: Document | HostFailure) -> str:
    assert isinstance(document, Document)
    return "\n".join(block.text for block in document.blocks)


@pytest.mark.gate("D-G03")
def test_two_columns_read_in_column_order() -> None:
    document = parse(pdfs.native_two_column(), [2])
    text = text_of(document)
    assert isinstance(document, Document)
    assert document.page == 2
    assert text.index("Heading of page 2") < text.index("Left column") < text.index("Right column")
    assert text.rindex("Left column") < text.index("Right column")
    assert all(block.page == 2 and block.region is not None for block in document.blocks)


@pytest.mark.gate("D-G03")
def test_technical_symbols_are_exact() -> None:
    text = text_of(parse(pdfs.table_symbols(), [1]))
    for symbol in pdfs.SYMBOLS:
        assert symbol in text, symbol
    assert pdfs.SYMBOL_LINE in text
    assert "−40.0" in text


@pytest.mark.gate("D-G03")
def test_a_ruled_table_keeps_its_empty_cell() -> None:
    document = parse(pdfs.table_symbols(), [1])
    assert isinstance(document, Document)
    (table,) = document.tables
    assert (table.rows, table.columns) == (4, 4)
    cells = {(cell.row, cell.column): cell for cell in table.cells}
    assert [cells[1, column].text for column in range(1, 5)] == list(pdfs.TABLE_ROWS[0])
    assert cells[3, 2].text == ""
    assert cells[4, 3].text == "−40.0"
    assert all(cell.region is not None and not cell.uncertain for cell in table.cells)
    assert document.blocks[table.block - 1].kind == "table_row"


def test_unmapped_font_text_is_uncertain() -> None:
    import pymupdf

    document = parse(pdfs.unmapped_font(), [1])
    assert isinstance(document, Document)
    assert document.blocks
    assert all(block.uncertain for block in document.blocks)
    assert all(block.source == "native" for block in document.blocks)
    with pymupdf.open(stream=pdfs.unmapped_font(), filetype="pdf") as pdf:
        assert page_kind(pdf[0]) == "scanned"
    assert unmapped(" ab")
    assert not unmapped("ordinary text, with one � in it and plenty more characters")


def test_page_kinds_follow_text_and_images() -> None:
    import pymupdf

    with pymupdf.open(stream=pdfs.mixed(), filetype="pdf") as pdf:
        assert [page_kind(pdf[0]), page_kind(pdf[1])] == ["native", "scanned"]
    with pymupdf.open(stream=pdfs.native_two_column(), filetype="pdf") as pdf:
        assert page_kind(pdf[0]) == "native"


def test_only_the_selected_pages_are_parsed() -> None:
    document = parse(pdfs.pages(), [2, 3])
    assert isinstance(document, Document)
    assert {block.page for block in document.blocks} == {2, 3}
    text = text_of(document)
    assert "Page 2" in text
    assert "Page 3" in text
    assert "Page 1\n" not in text + "\n"
    assert "Page 4" not in text
    assert document.page is None


def test_a_huge_page_is_refused_alone() -> None:
    document = parse(pdfs.huge_page(), [1, 2, 3])
    assert isinstance(document, Document)
    assert {block.page for block in document.blocks} == {1, 3}
    (failure,) = document.page_failures
    assert failure.page == 2
    assert failure.code == "limit"
    assert "14400" in failure.message


def test_a_page_the_document_lacks_is_reported() -> None:
    document = parse(pdfs.pages(3), [3, 4])
    assert isinstance(document, Document)
    assert {block.page for block in document.blocks} == {3}
    assert [(failure.page, failure.code) for failure in document.page_failures] == [(4, "unsupported")]


def test_recognition_is_not_offered_by_the_native_reader() -> None:
    reply = parse(pdfs.scanned(), [1], method="layout")
    assert isinstance(reply, HostFailure)
    assert reply.code == "unsupported"


@pytest.mark.gate("D-G05")
@pytest.mark.parametrize(
    ("body", "code"), [(pdfs.encrypted, "unsupported"), (pdfs.malformed, "malformed")], ids=["encrypted", "malformed"]
)
def test_encrypted_and_malformed_fail_cleanly(body: object, code: str) -> None:
    reply = parse(body(), [1])  # type: ignore[operator]
    assert isinstance(reply, HostFailure)
    assert reply.code == code


@pytest.mark.gate("D-G05")
def test_an_object_loop_or_bomb_ends_in_a_limit() -> None:
    started = time.monotonic()
    looped = parse(pdfs.object_loop(), [1])
    assert isinstance(looped, HostFailure)
    assert looped.code in ("malformed", "limit")
    bombed = parse(pdfs.stream_bomb(), [1])
    assert isinstance(bombed, Document)
    assert [(failure.page, failure.code) for failure in bombed.page_failures] == [(1, "limit")]
    assert bombed.blocks == ()
    assert time.monotonic() - started < 10
