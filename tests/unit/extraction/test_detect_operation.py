"""The worker's ``detect`` operation: which adopted format content is, by its bytes, without parsing it."""

from __future__ import annotations

import binary_fixtures as fixtures
import pytest

from grenslan.extraction.host import handle
from grenslan.extraction.protocol import PROTOCOL_VERSION

pytestmark = pytest.mark.gate("D-G06")


def detected(body: bytes, media_type: str = "text/plain") -> dict[str, object]:
    reply, attachments = handle({"operation": "detect", "media_type": media_type}, body)
    assert attachments == []
    return reply


@pytest.mark.parametrize(
    ("body", "media_type", "format"),
    [
        (b"<!doctype html><html><body><p>x</p></body></html>", "text/plain", "html"),
        (b'<html xmlns="http://www.w3.org/1999/xhtml"><body/></html>', "text/plain", "xhtml"),
        (b"plain words", "text/plain", "text"),
        (b"# Title", "text/markdown", "markdown"),
        (b"a,b\n1,2", "text/csv", "csv"),
        (b"a\tb\n1\t2", "text/tab-separated-values", "tsv"),
        (b'{"a": 1}', "text/plain", "json"),
        (b"<?xml version='1.0'?><root/>", "text/plain", "xml"),
        (fixtures.pdf(1), "text/plain", "pdf"),
        (fixtures.docx_file(), "text/plain", "docx"),
        (fixtures.xlsx_file(1), "text/plain", "xlsx"),
        (fixtures.pptx_file(1), "text/plain", "pptx"),
        (fixtures.image("PNG"), "text/plain", "png"),
        (fixtures.image("JPEG"), "text/plain", "jpeg"),
        (fixtures.image("WEBP"), "text/plain", "webp"),
        (fixtures.image("TIFF"), "text/plain", "tiff"),
        (fixtures.image("GIF"), "text/plain", "gif"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"/>', "text/plain", "svg"),
    ],
)
def test_detect_reports_each_adopted_format(body: bytes, media_type: str, format: str) -> None:
    assert detected(body, media_type) == {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "operation": "detect",
        "format": format,
    }


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"PK\x03\x04" + b"\x00" * 64, id="broken-zip"),
        pytest.param(b"\x7fELF\x02\x01\x01" + b"\x00" * 64, id="executable"),
        pytest.param(b"\x00\x01\x02\x03binary", id="binary"),
    ],
)
def test_detect_refuses_content_that_is_no_adopted_format(body: bytes) -> None:
    reply = detected(body)
    assert reply["status"] == "error"
    assert reply["code"] == "unsupported"


def test_detect_refuses_a_zip_that_is_not_office() -> None:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "not office")
    reply = detected(buffer.getvalue())
    assert reply["code"] == "unsupported"


def test_detected_reply_is_parsed() -> None:
    import json

    from grenslan.extraction.replies import Detected, parse_reply

    reply = detected(fixtures.pdf(1))
    assert parse_reply(json.dumps(reply).encode(), max_items=10) == Detected("pdf")
