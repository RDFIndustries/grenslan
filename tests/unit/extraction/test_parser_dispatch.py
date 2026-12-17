"""The parser worker's dispatch: detected and requested formats, and explicit failures (gates E-G03, E-G08)."""

from __future__ import annotations

from pathlib import Path

import pytest

from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Document, HostFailure, Reply, parse_frame

pytestmark = pytest.mark.gate("E-G03")

PAGES = Path(__file__).with_name("pages")


def run(body: bytes, media_type: str, **header: object) -> Reply:
    reply, attachments = handle(
        {"media_type": media_type, "max_items": 100, "max_recursion": 100, "max_output": 1 << 20, **header}, body
    )
    return parse_frame(encode_reply(reply, attachments), max_items=100)


def document(body: bytes, media_type: str, **header: object) -> Document:
    result = run(body, media_type, **header)
    assert isinstance(result, Document), result
    return result


def failure(body: bytes, media_type: str, **header: object) -> HostFailure:
    result = run(body, media_type, **header)
    assert isinstance(result, HostFailure), result
    return result


@pytest.mark.parametrize(
    ("name", "media_type", "expected"),
    [
        ("golden.txt", "text/plain", "text"),
        ("golden.md", "text/markdown", "markdown"),
        ("golden.csv", "text/csv", "csv"),
        ("golden.tsv", "text/tab-separated-values", "tsv"),
        ("golden.json", "application/json", "json"),
        ("golden.xml", "application/atom+xml", "xml"),
        ("golden-article.html", "text/html", "html"),
    ],
)
def test_each_golden_file_is_parsed_as_its_format(name: str, media_type: str, expected: str) -> None:
    found = document((PAGES / name).read_bytes(), media_type)
    assert found.format == expected
    assert found.blocks


def test_json_served_as_html_is_json() -> None:
    assert document(b'{"a": 1}', "text/html").format == "json"


def test_a_json_looking_text_that_is_not_json_is_text() -> None:
    found = document(b"{not json, just braces}", "text/plain")
    assert found.format == "text"
    assert found.blocks[0].text == "{not json, just braces}"


def test_declared_json_that_does_not_parse_is_malformed() -> None:
    assert failure(b"{not json", "application/json").code == "malformed"


@pytest.mark.parametrize(
    ("body", "named"),
    [
        (b"%PDF-1.7\n%...", "pdf"),
        (b"\x89PNG\r\n\x1a\n....", "png"),
        (b"GIF89a\x01\x00\x01\x00", "gif"),
    ],
)
def test_unsupported_content_is_named(body: bytes, named: str) -> None:
    reported = failure(body, "text/html")
    assert reported.code == "unsupported"
    assert named in reported.message


def test_a_requested_format_is_honored_when_the_content_is_valid_in_it() -> None:
    assert document(b'{"a": 1}', "application/json", format="csv").format == "csv"


def test_a_requested_format_the_content_is_not_valid_in_is_malformed() -> None:
    assert failure(b"plain words", "text/plain", format="json").code == "malformed"


def test_an_unknown_requested_format_is_unsupported() -> None:
    assert failure(b"plain words", "text/plain", format="pdf").code == "unsupported"


def test_undecodable_text_is_malformed() -> None:
    reported = failure(b"caf\xe9 au lait", "text/plain")
    assert reported.code == "malformed"
    assert "character set" in reported.message


def test_entity_expansion_is_unsupported() -> None:
    assert failure((PAGES / "laughs.xml").read_bytes(), "application/xml").code == "unsupported"


def test_deep_json_is_a_limit() -> None:
    assert failure(b"[" * 500 + b"]" * 500, "application/json").code == "limit"


def test_a_bare_scalar_declared_as_json_is_json() -> None:
    found = document(b"42", "application/json")
    assert (found.format, [block.text for block in found.blocks]) == ("json", ["42"])


def test_text_declared_as_json_is_malformed() -> None:
    assert failure(b"hello", "application/json").code == "malformed"


def test_an_html_fragment_declared_as_html_is_html() -> None:
    page = b"<head><title>Notes</title></head><body><article><h1>Notes</h1><p>" + b"Words of text. " * 30
    assert document(page + b"</p></article></body>", "text/html").format == "html"


def test_json_looking_text_deeper_than_the_parser_follows_is_text() -> None:
    body = b"[" * 200_000 + b" a run of brackets"
    found = document(body, "text/plain")
    assert found.format == "text"


def test_declared_json_deeper_than_the_parser_follows_is_a_limit_that_says_so() -> None:
    reported = failure(b"[" * 200_000 + b"]" * 200_000, "application/json", max_recursion=1_000_000)
    assert reported.code == "limit"
    assert "deeper than the parser can follow" in reported.message


def test_an_unknown_operation_is_malformed() -> None:
    found = run(b"hello", "text/plain", operation="execute")
    assert isinstance(found, HostFailure)
    assert found.code == "malformed"


def test_text_content_is_not_inspected() -> None:
    found = run(b"hello", "text/plain", operation="inspect")
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"


def test_an_office_parse_runs_the_doctype_guard_first() -> None:
    import binary_fixtures as fixtures

    found = failure(fixtures.with_doctype(fixtures.docx_rich(), "customXml/item1.xml"), "")
    assert found.code == "unsupported"


def test_an_xlsx_parse_without_a_sheet_is_malformed() -> None:
    import binary_fixtures as fixtures

    found = failure(fixtures.xlsx_rich(), "")
    assert found.code == "malformed"
    assert "names the sheet" in found.message


def test_office_files_are_parsed_by_their_reader() -> None:
    import binary_fixtures as fixtures

    assert document(fixtures.docx_rich(), "").format == "docx"
    assert document(fixtures.pptx_rich(), "").blocks[0].slide == 1
    sheet = document(fixtures.xlsx_rich(), "", sheet="Sales")
    assert (sheet.format, sheet.blocks[0].sheet) == ("xlsx", "Sales")


def test_an_unknown_sheet_is_an_invalid_request() -> None:
    import binary_fixtures as fixtures

    assert failure(fixtures.xlsx_rich(), "", sheet="Nope").code == "invalid"
