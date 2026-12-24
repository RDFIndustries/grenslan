"""Format detection by content within a bounded prefix, and text decoding without guessing (PC-041, gate E-G03)."""

from __future__ import annotations

import pytest

from grenslan.extraction.detect import PREFIX_BYTES, Detection, declared_format, decode, detect

pytestmark = pytest.mark.gate("E-G03")


@pytest.mark.parametrize(
    ("media_type", "expected"),
    [
        ("text/html; charset=utf-8", "html"),
        ("TEXT/HTML", "html"),
        ("application/xhtml+xml", "xhtml"),
        ("text/plain", "text"),
        ("text/markdown", "markdown"),
        ("text/x-markdown", "markdown"),
        ("application/json", "json"),
        ("application/ld+json", "json"),
        ("application/xml", "xml"),
        ("text/xml", "xml"),
        ("application/atom+xml", "xml"),
        ("image/svg+xml", None),
        ("text/csv", "csv"),
        ("text/tab-separated-values", "tsv"),
        ("application/pdf", None),
        ("", None),
    ],
)
def test_declared_format(media_type: str, expected: str | None) -> None:
    assert declared_format(media_type) == expected


@pytest.mark.parametrize(
    ("data", "binary"),
    [
        (b"%PDF-1.7\n", "pdf"),
        (b"\x89PNG\r\n\x1a\n....", "png"),
        (b"\xff\xd8\xff\xe0....", "jpeg"),
        (b"GIF89a....", "gif"),
        (b"RIFF\x10\x00\x00\x00WEBPVP8 ", "webp"),
        (b"II*\x00....", "tiff"),
        (b"MM\x00*....", "tiff"),
        (b"PK\x03\x04....", "zip"),
        (b"plain words then a \x00 byte", "binary"),
    ],
)
def test_binary_content_is_named_not_parsed(data: bytes, binary: str) -> None:
    assert detect(data, "text/html") == Detection(format=None, binary=binary)


@pytest.mark.parametrize("declared", ["text/plain", "application/json", "text/html", ""])
def test_html_is_detected_whatever_is_declared(declared: str) -> None:
    for page in (b"<!DOCTYPE html><html><body>x</body></html>", b"\n  <html lang='en'><p>x</p></html>"):
        assert detect(page, declared) == Detection("html")


def test_xhtml_by_namespace() -> None:
    page = b'<?xml version="1.0"?>\n<html xmlns="http://www.w3.org/1999/xhtml"><body/></html>'
    assert detect(page, "application/xml") == Detection("xhtml")


def test_svg_is_reported_not_parsed() -> None:
    assert detect(b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml") == Detection(
        None, "svg"
    )


def test_other_xml_is_xml() -> None:
    assert detect(b'<?xml version="1.0"?><feed><entry/></feed>', "text/plain") == Detection("xml")
    assert detect(b"<feed><entry/></feed>", "application/xml") == Detection("xml")


def test_markup_declared_as_text_stays_text_unless_it_is_a_document() -> None:
    assert detect(b"<b>bold</b> is how you write bold", "text/plain") == Detection("text")


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("text/markdown", "markdown"),
        ("text/csv", "csv"),
        ("text/tab-separated-values", "tsv"),
        ("text/plain", "text"),
        ("application/octet-stream", "text"),
        ("", "text"),
    ],
)
def test_declared_type_chooses_among_text_formats(declared: str, expected: str) -> None:
    assert detect(b"a,b\n1,2\n", declared) == Detection(expected)


@pytest.mark.parametrize("data", [b'{"a": 1}', b"  [1, 2]", b"\xef\xbb\xbf{}"])
def test_a_json_start_is_a_json_candidate(data: bytes) -> None:
    assert detect(data, "text/html") == Detection("json")


def test_detection_reads_only_the_prefix() -> None:
    data = b"a" * PREFIX_BYTES + b"\x00%PDF"
    assert detect(data, "text/plain") == Detection("text")


def test_utf16_text_is_not_mistaken_for_binary() -> None:
    assert detect("hello, world".encode("utf-16"), "text/plain") == Detection("text")


def test_bom_wins_over_the_declared_charset() -> None:
    assert decode(b"\xef\xbb\xbf" + "café".encode(), "text/plain; charset=latin-1") == "café"
    assert decode("café".encode("utf-16"), "text/plain; charset=utf-8") == "café"


def test_declared_charset_is_used() -> None:
    assert decode("café".encode("latin-1"), 'text/plain; charset="ISO-8859-1"') == "café"


def test_utf8_is_the_default() -> None:
    assert decode("漢字".encode(), "text/plain") == "漢字"


@pytest.mark.parametrize(
    ("data", "media_type"),
    [(b"caf\xe9", "text/plain"), (b"x", "text/plain; charset=no-such-charset"), (b"\xff\xfe\x00", "text/csv")],
)
def test_undecodable_text_raises(data: bytes, media_type: str) -> None:
    with pytest.raises((UnicodeDecodeError, LookupError)):
        decode(data, media_type)


@pytest.mark.parametrize(
    "page", [b"<head><title>x</title></head><body><p>y</p></body>", b"  <p>Hello</p>", b"<!-- c --><div/>"]
)
def test_declared_html_that_starts_with_markup_is_html(page: bytes) -> None:
    assert detect(page, "text/html") == Detection("html")
    assert detect(page, "application/xhtml+xml") == Detection("xhtml")


@pytest.mark.parametrize("data", [b"42", b'"ok"', b"true", b"null", b"hello"])
def test_declared_json_is_parsed_as_json_whatever_it_starts_with(data: bytes) -> None:
    assert detect(data, "application/json") == Detection("json")


def test_declared_xml_is_parsed_as_xml_whatever_it_starts_with() -> None:
    assert detect(b"not markup", "application/xml") == Detection("xml")
