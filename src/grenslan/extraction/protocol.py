"""The protocol between the service and a parser worker, and the service's checks on what a worker returns.

A request is a 4-byte big-endian header length, a UTF-8 JSON header object
that states the body's ``size``, then exactly that many body bytes: the
captured content to parse. The worker answers with one UTF-8 JSON object on
standard output and exits.

Everything a worker returns is untrusted (AD-437): a parser may have been
subverted by the content it parsed. ``parse_reply`` accepts only the closed
shape below, with a bound on every string and list and no control characters
other than tab and newline, and only then builds the service's own values.
Anything else raises ``ProtocolViolation``.
"""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, BinaryIO, Literal, cast

from jsonschema import Draft202012Validator

from grenslan.search.urls import MAX_URL_CHARS

PROTOCOL_VERSION = 1
METADATA_CHARS = 2048
HEADING_CHARS = 1024
LINK_TEXT_CHARS = 1024
MESSAGE_CHARS = 512
METADATA_FIELDS = ("title", "author", "date", "language", "site_name", "description")
FAILURE_CODES = ("malformed", "unsupported", "limit")
# The deepest a valid reply nests: object, list, object, string.
MAX_DEPTH = 4

_HEADER = struct.Struct(">I")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

type FailureCode = Literal["malformed", "unsupported", "limit"]


class ProtocolViolation(Exception):
    """A request or reply outside the protocol."""


@dataclass(frozen=True, slots=True)
class HtmlFacts:
    """What the worker found in an HTML capture: metadata, headings in order, links in order."""

    title: str | None
    author: str | None
    date: str | None
    language: str | None
    site_name: str | None
    description: str | None
    headings: tuple[tuple[int, str], ...]
    links: tuple[tuple[str, str], ...]
    text_chars: int


@dataclass(frozen=True, slots=True)
class HostFailure:
    """The worker's own report that it could not parse the content."""

    code: FailureCode
    message: str


def _text(max_chars: int) -> dict[str, Any]:
    return {"type": "string", "maxLength": max_chars}


_OK: dict[str, Any] = {
    "type": "object",
    "properties": {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "format": {"const": "html"},
        "metadata": {
            "type": "object",
            "properties": {name: _text(METADATA_CHARS) for name in METADATA_FIELDS},
            "additionalProperties": False,
        },
        "headings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"level": {"type": "integer", "minimum": 1, "maximum": 6}, "text": _text(HEADING_CHARS)},
                "required": ["level", "text"],
                "additionalProperties": False,
            },
        },
        "links": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"url": {**_text(MAX_URL_CHARS), "minLength": 1}, "text": _text(LINK_TEXT_CHARS)},
                "required": ["url", "text"],
                "additionalProperties": False,
            },
        },
        "text_chars": {"type": "integer", "minimum": 0},
    },
    "required": ["protocol", "status", "format", "metadata", "headings", "links", "text_chars"],
    "additionalProperties": False,
}
_ERROR: dict[str, Any] = {
    "type": "object",
    "properties": {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "error"},
        "code": {"enum": list(FAILURE_CODES)},
        "message": _text(MESSAGE_CHARS),
    },
    "required": ["protocol", "status", "code", "message"],
    "additionalProperties": False,
}
_VALIDATOR = Draft202012Validator({"oneOf": [_OK, _ERROR]})


def unsupported(message: str) -> dict[str, object]:
    """The reply a worker sends for content it has no parser for, or none it could extract."""
    return {"protocol": PROTOCOL_VERSION, "status": "error", "code": "unsupported", "message": message}


def encode_request(header: Mapping[str, object], body: bytes) -> bytes:
    """A request frame: the header, with the body's size added, then the body."""
    encoded = json.dumps({**header, "size": len(body)}, separators=(",", ":")).encode()
    return _HEADER.pack(len(encoded)) + encoded + body


def _read_exactly(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ProtocolViolation("the request ended early")
    return data


def decode_request(stream: BinaryIO, max_header: int, max_body: int) -> tuple[dict[str, object], bytes]:
    """Read one request frame; refuse a header or body over its bound before reading it."""
    (length,) = _HEADER.unpack(_read_exactly(stream, _HEADER.size))
    if length > max_header:
        raise ProtocolViolation("the request header is too long")
    try:
        header = json.loads(_read_exactly(stream, length))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProtocolViolation("the request header is not JSON") from error
    size = header.get("size") if isinstance(header, dict) else None
    if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= max_body:
        raise ProtocolViolation("the request body size is missing or over the bound")
    return header, _read_exactly(stream, size)


def _depth_within(raw: str, limit: int) -> bool:
    """Whether brackets outside strings nest no deeper than ``limit``, checked before parsing."""
    depth = 0
    in_string = escaped = False
    for character in raw:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > limit:
                return False
        elif character in "]}":
            depth -= 1
    return True


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [*value.keys(), *(text for item in value.values() for text in _strings(item))]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def parse_reply(raw: bytes, *, max_items: int) -> HtmlFacts | HostFailure:
    """Check a worker's reply and build the service's values from it; raises ``ProtocolViolation``."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ProtocolViolation("the reply is not UTF-8") from error
    if not _depth_within(text, MAX_DEPTH):
        raise ProtocolViolation("the reply nests too deeply")
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise ProtocolViolation("the reply is not JSON") from error
    if not _VALIDATOR.is_valid(value):
        raise ProtocolViolation("the reply does not have the protocol's shape")
    if any(_CONTROL.search(item) for item in _strings(value)):
        raise ProtocolViolation("the reply contains control characters")
    if value["status"] == "error":
        return HostFailure(cast(FailureCode, value["code"]), value["message"])
    if len(value["headings"]) > max_items or len(value["links"]) > max_items:
        raise ProtocolViolation("the reply lists more items than the limit")
    metadata = value["metadata"]
    return HtmlFacts(
        title=metadata.get("title"),
        author=metadata.get("author"),
        date=metadata.get("date"),
        language=metadata.get("language"),
        site_name=metadata.get("site_name"),
        description=metadata.get("description"),
        headings=tuple((item["level"], item["text"]) for item in value["headings"]),
        links=tuple((item["url"], item["text"]) for item in value["links"]),
        text_chars=value["text_chars"],
    )
