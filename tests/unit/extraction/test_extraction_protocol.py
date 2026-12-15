"""The parser worker's wire protocol and the service's re-validation of its replies (gate E-G08)."""

from __future__ import annotations

import io
import json

import pytest

from grenslan.extraction.protocol import PROTOCOL_VERSION, ProtocolViolation, decode_request, encode_request
from grenslan.extraction.replies import HostFailure, HtmlFacts, parse_reply

pytestmark = pytest.mark.gate("E-G08")


def reply(**overrides: object) -> bytes:
    value: dict[str, object] = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": "html",
        "metadata": {"title": "Golden", "author": "A. Writer", "language": "en"},
        "headings": [{"level": 1, "text": "Golden"}, {"level": 2, "text": "Details"}],
        "links": [{"url": "https://example.test/a", "text": "A"}],
        "text_chars": 120,
        "truncated": False,
    }
    value.update(overrides)
    return json.dumps(value).encode()


def test_round_trip_request() -> None:
    body = b"<html><body>hello</body></html>"
    header, read = decode_request(io.BytesIO(encode_request({"format": "html"}, body)), 4096, 1024)
    assert header == {"format": "html", "size": len(body)}
    assert read == body


def test_request_longer_than_declared_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        decode_request(io.BytesIO(encode_request({"format": "html"}, b"x" * 2048)), 4096, 1024)


def test_truncated_request_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        decode_request(io.BytesIO(encode_request({"format": "html"}, b"abcdef")[:-2]), 4096, 1024)


def test_valid_reply_becomes_html_facts() -> None:
    facts = parse_reply(reply(), max_items=10)
    assert facts == HtmlFacts(
        title="Golden",
        author="A. Writer",
        date=None,
        language="en",
        site_name=None,
        description=None,
        headings=((1, "Golden"), (2, "Details")),
        links=(("https://example.test/a", "A"),),
        text_chars=120,
        truncated=False,
    )


def test_error_reply_becomes_host_failure() -> None:
    raw = json.dumps({"protocol": 1, "status": "error", "code": "malformed", "message": "bad markup"}).encode()
    assert parse_reply(raw, max_items=10) == HostFailure("malformed", "bad markup")


@pytest.mark.parametrize(
    "raw",
    [
        reply(extra=1),
        reply(metadata={"title": "t", "color": "red"}),
        reply(headings=[{"level": 1, "text": "x", "id": 3}]),
    ],
)
def test_unknown_key_is_refused(raw: bytes) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


@pytest.mark.parametrize(
    "raw",
    [
        reply(metadata={"title": "t" * 2049}),
        reply(headings=[{"level": 1, "text": "h" * 1025}]),
        reply(links=[{"url": "https://e.test/" + "a" * 8192, "text": "x"}]),
        json.dumps({"protocol": 1, "status": "error", "code": "limit", "message": "m" * 513}).encode(),
    ],
)
def test_an_overlong_field_is_refused(raw: bytes) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


def test_too_many_links_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(links=[{"url": f"https://e.test/{n}", "text": ""} for n in range(11)]), max_items=10)


def test_wrong_protocol_version_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(protocol=2), max_items=10)


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b"\xff\xfe", b"[" * 100 + b"]" * 100])
def test_not_json_is_refused(raw: bytes) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


@pytest.mark.parametrize("level", [0, 7, "1", True])
def test_heading_level_out_of_range_is_refused(level: object) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(headings=[{"level": level, "text": "x"}]), max_items=10)


def test_control_characters_are_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(metadata={"title": "a\x00b"}), max_items=10)


def test_negative_text_length_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(text_chars=-1), max_items=10)


def test_a_huge_integer_is_refused() -> None:
    raw = reply().replace(b'"text_chars": 120', b'"text_chars": ' + b"1" * 5000)
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


@pytest.mark.parametrize("escaped", ["\\udc80", "\\ud800x", "\\u0085", "\\u009b", "\\u202e", "\\u2066"])
def test_unpaired_surrogates_c1_controls_and_bidi_controls_are_refused(escaped: str) -> None:
    raw = reply(metadata={"title": "PLACEHOLDER"}).replace(b"PLACEHOLDER", escaped.encode())
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


def test_a_reply_without_the_truncation_flag_is_refused() -> None:
    value = json.loads(reply())
    del value["truncated"]
    with pytest.raises(ProtocolViolation):
        parse_reply(json.dumps(value).encode(), max_items=10)
