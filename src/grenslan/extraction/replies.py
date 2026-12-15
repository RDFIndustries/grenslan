"""The service's checks on a parser worker's reply, and the values built from it (AD-437).

Everything a worker returns is untrusted: a parser may have been subverted by
the content it parsed. ``parse_reply`` accepts only the closed shape below,
with a bound on every string and list, nesting no deeper than the shape
needs, no control characters other than tab and newline, no unpaired
surrogates and no bidirectional overrides, and only then
builds the service's own values. Anything else raises ``ProtocolViolation``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, cast

from jsonschema import Draft202012Validator

from grenslan.extraction.protocol import (
    FAILURE_CODES,
    HEADING_CHARS,
    LINK_TEXT_CHARS,
    MESSAGE_CHARS,
    METADATA_CHARS,
    METADATA_FIELDS,
    PROTOCOL_VERSION,
    FailureCode,
    ProtocolViolation,
)
from grenslan.search.urls import MAX_URL_CHARS

# The deepest a valid reply nests: object, list, object, string.
MAX_DEPTH = 4
# C0 and C1 controls other than tab and newline, unpaired surrogates (which
# cannot be encoded again), and the bidirectional overrides and isolates that
# can make displayed text differ from its content.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")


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
    truncated: bool
    """Whether the worker stopped at the item limit or cut a value to its bound."""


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
        "truncated": {"type": "boolean"},
    },
    "required": ["protocol", "status", "format", "metadata", "headings", "links", "text_chars", "truncated"],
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
    except ValueError as error:  # JSONDecodeError, and integers longer than Python converts
        raise ProtocolViolation("the reply is not JSON within the protocol's bounds") from error
    if not _VALIDATOR.is_valid(value):
        raise ProtocolViolation("the reply does not have the protocol's shape")
    if any(_UNSAFE.search(item) for item in _strings(value)):
        raise ProtocolViolation("the reply contains control characters or unpaired surrogates")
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
        truncated=value["truncated"],
    )
