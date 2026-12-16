"""The protocol between the service and a parser worker: request framing and the bounds of a reply.

A request is a 4-byte big-endian header length, a UTF-8 JSON header object
that states the body's ``size``, then exactly that many body bytes: the
captured content to parse. The worker answers with one UTF-8 JSON object on
standard output and exits: either a failure, or the whole document as an
ordered list of blocks with its links, structure nodes and columns.
``grenslan.extraction.replies`` holds the
service's checks on that reply; this module stays small because the worker
imports it on every start.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Mapping
from typing import BinaryIO, Literal

PROTOCOL_VERSION = 3
METADATA_CHARS = 2048
COLUMN_CHARS = 1024
LINK_TEXT_CHARS = 1024
MESSAGE_CHARS = 512
MAX_BLOCK_CHARS = 65536
MAX_BLOCKS = 1 << 18
PATH_CHARS = 4096
METADATA_FIELDS = ("title", "author", "date", "language", "site_name", "description", "canonical_url")
FAILURE_CODES = ("malformed", "unsupported", "limit")
FORMATS = ("html", "xhtml", "text", "markdown", "json", "xml", "csv", "tsv")
BLOCK_KINDS = (
    "heading",
    "paragraph",
    "list_item",
    "table_row",
    "code",
    "quote",
    "value",
    "element",
    "attribute",
    "header",
    "record",
)
NODE_TYPES = ("object", "array", "element")

_HEADER = struct.Struct(">I")

type FailureCode = Literal["malformed", "unsupported", "limit"]


class ProtocolViolation(Exception):
    """A request or reply outside the protocol."""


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
