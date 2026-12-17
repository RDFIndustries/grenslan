"""The protocol between the service and a parser worker: request framing and the bounds of a reply.

A request is a 4-byte big-endian header length, a UTF-8 JSON header object
that states the body's ``size``, then exactly that many body bytes: the
captured content. The header names the ``operation`` (``parse`` by default)
and may carry a ``selection`` of pages, a region, a sheet, a slide or a frame.
The worker answers on standard output with one reply frame and exits: a
4-byte big-endian length, a UTF-8 JSON object, then the bytes of the binary
attachments the object declares, in order. The object is a failure, the
whole document of a ``parse`` as an ordered list of blocks with its links,
structure nodes and columns, or the facts of an ``inspect``.
``grenslan.extraction.replies`` holds the
service's checks on that reply; this module stays small because the worker
imports it on every start.
"""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Mapping, Sequence
from typing import BinaryIO, Literal

PROTOCOL_VERSION = 8
METADATA_CHARS = 2048
COLUMN_CHARS = 1024
LINK_TEXT_CHARS = 1024
MESSAGE_CHARS = 512
MAX_BLOCK_CHARS = 65536
MAX_BLOCKS = 1 << 18
PATH_CHARS = 4096
METADATA_FIELDS = ("title", "author", "date", "language", "site_name", "description", "canonical_url")
FAILURE_CODES = ("malformed", "unsupported", "limit", "invalid")
FORMATS = ("html", "xhtml", "text", "markdown", "json", "xml", "csv", "tsv")
PAGED_FORMATS = ("pdf",)
"""Binary formats a ``parse`` reads into page documents: each block names its page and region."""
OFFICE_FORMATS = ("docx", "xlsx", "pptx")
"""Office formats a ``parse`` reads: DOCX and PPTX whole, an XLSX one sheet at a time."""
IMAGE_FORMATS = ("png", "jpeg", "webp", "tiff", "gif", "svg")
"""The image formats a worker reply names: an SVG's text, or the text recognized in an image."""
MAX_NOTES = 8
"""The most notes a reply carries about what the reading could not do."""
BINARY_FORMATS = ("pdf", "docx", "xlsx", "pptx", "png", "jpeg", "webp", "tiff", "gif", "svg")
OPERATIONS = ("parse", "inspect", "detect", "render", "media", "check", "ocr", "transform")
COUNTS = ("pages", "sheets", "slides", "frames")
ORIENTATION_NAMES = (
    "normal", "mirror-horizontal", "rotate-180", "mirror-vertical",
    "transpose", "rotate-90", "transverse", "rotate-270",
)  # fmt: skip
"""EXIF orientations 1 to 8 by name: how a viewer turns an image's stored pixels into the displayed image."""
METADATA_VALUE_CHARS = 1024
"""The longest embedded metadata value an inspection reports; longer values are cut."""
UNSAFE_TEXT = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
"""Characters no reply string may hold: C0 and C1 controls other than tab and newline, unpaired surrogates, and the
bidirectional overrides and isolates that can make displayed text differ from its content."""
ATTACHMENT_MEDIA_TYPES = ("image/png", "image/jpeg", "image/webp", "image/tiff", "image/gif")
MAX_ATTACHMENTS = 64
NAME_CHARS = 128
MAX_PAGE_POINTS = 14400
"""The largest page side, and so the largest region coordinate, in PDF points: PDF's own bound of 200 inches."""
BLOCK_SOURCES = ("native", "ocr")
CONFIDENCE_METHODS = ("tesseract-word-mean",)
"""How a block's confidence was measured: the mean of Tesseract's word confidences, scaled to 0 to 1."""
MAX_SPAN = 65534
"""The largest row or column span a cell may report: HTML's own bound on ``rowspan``."""
MAX_TABLE_EXTENT = 1 << 20
"""The most rows or columns a table may report."""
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
    "cell",
)
VALUE_TYPES = ("text", "number", "boolean", "date", "error")
"""What a spreadsheet cell's stored value is; a cell that stores none has no type."""
FORMULA_CHARS = 8192
CELL_REFERENCE = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
"""A single cell's A1 reference: column letters, then a row number."""
CELL_RANGE = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,6}(:[A-Z]{1,3}[1-9][0-9]{0,6})?$")
"""A cell or a rectangle of cells in A1 form, such as ``B2`` or ``B2:D9``."""
DOCUMENT_PARTS = ("header", "footer", "footnote", "endnote")
"""The parts of a word-processing document read after its body, each as its own section."""
SHEET_NAME_CHARS = 255
"""The longest sheet name read. Excel allows 31 characters, but the file format sets no limit and some generators
write longer ones; a sheet whose name is longer still is left out of listings, which are then marked cut."""
OBJECT_CHARS = 512
NODE_TYPES = ("object", "array", "element")

_HEADER = struct.Struct(">I")

type FailureCode = Literal["malformed", "unsupported", "limit", "invalid"]


class ProtocolViolation(Exception):
    """A request or reply outside the protocol."""


def unsupported(message: str) -> dict[str, object]:
    """The reply a worker sends for content it has no parser for, or none it could extract."""
    return {"protocol": PROTOCOL_VERSION, "status": "error", "code": "unsupported", "message": message}


def encode_request(header: Mapping[str, object], body: bytes) -> bytes:
    """A request frame: the header, with the body's size added, then the body."""
    encoded = json.dumps({**header, "size": len(body)}, separators=(",", ":")).encode()
    return _HEADER.pack(len(encoded)) + encoded + body


def encode_reply(reply: Mapping[str, object], attachments: Sequence[bytes]) -> bytes:
    """A reply frame: the JSON object's length, the object, then each attachment's bytes in order."""
    encoded = json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode()
    return _HEADER.pack(len(encoded)) + encoded + b"".join(attachments)


def split_reply(frame: bytes) -> tuple[bytes, bytes]:
    """A reply frame's JSON object and the attachment bytes after it; raises ``ProtocolViolation``."""
    if len(frame) < _HEADER.size:
        raise ProtocolViolation("the reply ended before its length")
    (length,) = _HEADER.unpack_from(frame)
    end = _HEADER.size + length
    if end > len(frame):
        raise ProtocolViolation("the reply ended before its object")
    return frame[_HEADER.size : end], frame[end:]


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
