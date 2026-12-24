"""The service's checks on a parser worker's reply, and the values built from it (AD-437).

Everything a worker returns is untrusted: a parser may have been subverted by
the content it parsed. ``parse_reply`` accepts only the closed shape below,
with a bound on every string and list, nesting no deeper than the shape
needs, no control characters other than tab and newline, no unpaired
surrogates and no bidirectional overrides, and only then
builds the service's own values. Anything else raises ``ProtocolViolation``.

``parse_frame`` takes a worker's whole reply frame: its JSON object goes
through ``parse_reply``, and the bytes after it must be exactly the
attachments an inspection declares, each of a listed image media type and
starting with that type's signature. ``parse_reply`` alone checks a JSON
object, as a stored document is checked.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator

from grenslan.extraction.protocol import (
    ATTACHMENT_MEDIA_TYPES,
    BINARY_FORMATS,
    BLOCK_KINDS,
    BLOCK_SOURCES,
    CELL_RANGE,
    CELL_REFERENCE,
    COLUMN_CHARS,
    COUNTS,
    DOCUMENT_PARTS,
    FAILURE_CODES,
    FORMATS,
    FORMULA_CHARS,
    IMAGE_FORMATS,
    LINK_TEXT_CHARS,
    MAX_ATTACHMENTS,
    MAX_BLOCK_CHARS,
    MAX_BLOCKS,
    MAX_NOTES,
    MAX_PAGE_POINTS,
    MAX_SPAN,
    MAX_TABLE_EXTENT,
    MESSAGE_CHARS,
    METADATA_CHARS,
    METADATA_FIELDS,
    METADATA_VALUE_CHARS,
    NAME_CHARS,
    NODE_TYPES,
    OBJECT_CHARS,
    OFFICE_FORMATS,
    ORIENTATION_NAMES,
    PAGED_FORMATS,
    PATH_CHARS,
    PROTOCOL_VERSION,
    SHEET_NAME_CHARS,
    UNSAFE_TEXT,
    VALUE_TYPES,
    FailureCode,
    ProtocolViolation,
    split_reply,
)
from grenslan.search.urls import MAX_URL_CHARS

# The deepest a valid reply nests its containers: the reply, a list, a list's object. Its blocks nest one deeper,
# for a block's region, and its tables three deeper, for a table's cells, each cell and its region
# (``_shape_within``). An Office inspection's facts nest one deeper, for each listed sheet, slide or name.
MAX_DEPTH = 3
_DEEPER = {"image": 1, "blocks": 1, "tables": 3, "attachments": 1, "oversized": 1, "office": 1}
_UNSAFE = UNSAFE_TEXT
_PATH_KINDS = frozenset({"value", "element", "attribute"})
_CELL_FIELDS = ("cell", "value_type", "formula", "cached")
_OFFICE_FIELDS = ("sheet", "cell", "slide", "object", "part", "value_type", "formula", "cached")


@dataclass(frozen=True, slots=True)
class Block:
    """One unit of a document's text, in document order, with the fields its kind has."""

    kind: str
    text: str
    level: int | None = None
    """A heading's level, 1 to 6."""
    path: str | None = None
    """A JSON Pointer or restricted XML path; absent only for a JSON document that is a bare scalar."""
    record: int | None = None
    """A CSV or TSV record's one-based number, the header row not counted."""
    page: int | None = None
    """The one-based page the block is on, for a paged format."""
    region: tuple[float, float, float, float] | None = None
    """The block's box on its page in PDF points, top-left origin: x, y, width, height."""
    source: Literal["native", "ocr"] = "native"
    """Whether the text is the source's own or was recognized from pixels."""
    confidence: float | None = None
    """A measured certainty, 0 to 1, by the method ``CONFIDENCE_METHODS`` names."""
    uncertain: bool = False
    """Whether the text's characters may not be the source's own (TC-051)."""
    sheet: str | None = None
    """The spreadsheet sheet a ``cell`` block is in."""
    cell: str | None = None
    """A ``cell`` block's A1 reference in its sheet."""
    slide: int | None = None
    """The one-based slide the block is on, for a presentation."""
    object: str | None = None
    """The slide object or drawing the block comes from: its name and id, or ``notes`` for speaker notes."""
    part: str | None = None
    """For a word-processing document, the part read after the body that holds the block (``DOCUMENT_PARTS``)."""
    hidden: bool = False
    """Whether the block is on a hidden slide or sheet: the service leaves it out unless it is named."""
    value_type: str | None = None
    """A ``cell`` block's stored value's type (``VALUE_TYPES``); None when the cell stores no value."""
    formula: str | None = None
    """A ``cell`` block's formula as written, never evaluated."""
    cached: bool | None = None
    """Whether a ``cell`` block's file stores a value for it; the text is that value, or empty."""


@dataclass(frozen=True, slots=True)
class DocLink:
    url: str
    text: str
    block: int
    """The one-based index of the block the link is in."""


@dataclass(frozen=True, slots=True)
class Node:
    """A container in a JSON or XML hierarchy; the root's path is empty."""

    path: str
    type: str
    count: int


@dataclass(frozen=True, slots=True)
class TableCell:
    """One cell of a table: its one-based position, its text and how far it spans."""

    row: int
    column: int
    text: str
    header: bool = False
    row_span: int = 1
    column_span: int = 1
    uncertain: bool = False
    """Whether the cell's position or characters are not known to be the source table's."""
    region: tuple[float, float, float, float] | None = None
    """The cell's box on its page in PDF points, top-left origin: x, y, width, height."""


@dataclass(frozen=True, slots=True)
class DocTable:
    """A table: its first row is block ``block`` (one-based), and its cells cover ``rows`` by ``columns``.

    A ``records`` table, a CSV or TSV document's, lists no cells: its rows are the header and record blocks,
    whose cells are their text split at tabs, and ``uncertain_rows`` names the rows where a cell holds a tab.
    """

    block: int
    rows: int
    columns: int
    cells: tuple[TableCell, ...] = ()
    title: str | None = None
    records: bool = False
    uncertain_rows: tuple[int, ...] = ()
    complete: bool = True
    """False when cells or uncertain rows stopped at the item limit; nothing after the last listed is described."""
    sheet: bool = False
    """A spreadsheet sheet's table, listing no cells: its cells are the ``cell`` blocks from ``block`` on."""
    origin: tuple[int, int] = (1, 1)
    """The sheet row and column of a sheet table's top-left cell."""
    merges: tuple[str, ...] = ()
    """A sheet table's merged ranges in A1 form, each spanning from its top-left cell."""


@dataclass(frozen=True, slots=True)
class PageFailure:
    """A page the worker was asked for and did not read, and why; the other pages were read."""

    page: int
    code: FailureCode
    message: str


@dataclass(frozen=True, slots=True)
class Document:
    """What the worker found in a capture: its format, metadata, blocks in order, links, nodes and columns."""

    format: str
    metadata: dict[str, str]
    blocks: tuple[Block, ...]
    links: tuple[DocLink, ...]
    nodes: tuple[Node, ...]
    columns: tuple[str, ...]
    truncated: bool
    """Whether the worker left content out: a value over its bound, or blocks past the output limit."""
    listing_truncated: bool = False
    """Whether links, nodes, columns or table cells stopped at the item limit; the blocks are unaffected."""
    tables: tuple[DocTable, ...] = ()
    page: int | None = None
    """The one-based page this document holds, when it is one page of a paged format."""
    page_failures: tuple[PageFailure, ...] = ()
    notes: tuple[str, ...] = ()
    """What the reading could not do, such as an SVG's stylesheets it did not apply, in the worker's words."""


@dataclass(frozen=True, slots=True)
class Attachment:
    """Binary output a worker returned with its reply, checked against its declared media type."""

    name: str
    media_type: str
    data: bytes


@dataclass(frozen=True, slots=True)
class Detected:
    """Which adopted format content is, by its bytes, without having parsed it."""

    format: str


@dataclass(frozen=True, slots=True)
class PageFact:
    """One page of an inspected PDF: its size in points, its kind and how much text its text layer has."""

    page: int
    width: float
    height: float
    kind: str
    """``native``, ``scanned`` or ``mixed`` (``grenslan.extraction.pdf.page_kind``)."""
    text_chars: int


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    """One entry of a PDF's outline: its nesting level from 1, its title and the page it points to."""

    level: int
    title: str
    page: int


@dataclass(frozen=True, slots=True)
class Inspected:
    """What a worker found inspecting binary content, without extracting it."""

    format: str
    metadata: dict[str, str]
    counts: dict[str, int]
    image: dict[str, object] | None
    encrypted: bool
    repaired: bool = False
    """The parser had to repair the content to read it, so what it reports may be incomplete."""
    attachments: tuple[Attachment, ...] = ()
    pages_detail: tuple[PageFact, ...] = ()
    outline: tuple[OutlineEntry, ...] = ()
    listing_truncated: bool = False
    """Whether the page facts or outline stopped at the item limit."""
    svg: dict[str, object] | None = None
    """For an SVG, whether stylesheets shape it (``styled``) and how many external references it makes."""
    office: dict[str, object] | None = None
    """For an Office file, its structure (sections, sheets, slides, named ranges, tables) and inert content."""


@dataclass(frozen=True, slots=True)
class RenderedImage:
    """One rendered page or region: the page, the region of it in points, the dpi used and the image's size."""

    page: int
    region: tuple[float, float, float, float]
    dpi: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Rendered:
    """Rendered images, each with its facts, in the order the pages were asked; ``attachments`` holds the bytes."""

    images: tuple[RenderedImage, ...]
    attachments: tuple[Attachment, ...] = ()


@dataclass(frozen=True, slots=True)
class Transformed:
    """One image a transform made, with its facts (format, size, frame, geometry and the metadata it kept);
    ``attachments`` holds its bytes."""

    facts: dict[str, object]
    attachments: tuple[Attachment, ...] = ()


@dataclass(frozen=True, slots=True)
class PlacedImage:
    """An embedded image: a PDF's, by the page it is first drawn on, where on that page in points, and the PDF's own
    name; an Office file's, by the object that places it and the sheet or slide that object is on."""

    page: int | None
    region: tuple[float, float, float, float] | None
    name: str | None = None
    sheet: str | None = None
    slide: int | None = None
    object: str | None = None


@dataclass(frozen=True, slots=True)
class Media:
    """Embedded images in page order with their bytes in ``attachments``; those too large to extract; and the
    index of the next image when the listing stopped at the item limit."""

    images: tuple[PlacedImage, ...]
    oversized: tuple[PlacedImage, ...]
    following: int | None
    attachments: tuple[Attachment, ...] = ()
    external: tuple[str, ...] = ()
    """The targets of pictures an Office file links from outside itself, listed and never fetched."""
    notes: tuple[str, ...] = ()
    """What the worker left out or found hidden, such as the hidden slides or sheets of an Office file."""


@dataclass(frozen=True, slots=True)
class CheckedImage:
    """What a worker found an image to be: its media type, or None when it is no image within the bounds."""

    media_type: str | None
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Checked:
    """The check of a batch of images, in the order they were sent."""

    images: tuple[CheckedImage, ...]


@dataclass(frozen=True, slots=True)
class HostFailure:
    """The worker's own report that it could not parse the content."""

    code: FailureCode
    message: str


def _text(max_chars: int) -> dict[str, Any]:
    return {"type": "string", "maxLength": max_chars}


def _closed(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


_POINT = {"type": "number", "minimum": 0, "maximum": MAX_PAGE_POINTS}
_REGION = {"type": "array", "items": _POINT, "minItems": 4, "maxItems": 4}
_PAGE = {"type": "integer", "minimum": 1, "maximum": 1 << 31}


_OK: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "format": {"enum": [*FORMATS, *PAGED_FORMATS, *IMAGE_FORMATS, *OFFICE_FORMATS]},
        "page": _PAGE,
        "metadata": _closed({name: _text(METADATA_CHARS) for name in METADATA_FIELDS}, []),
        "notes": {"type": "array", "maxItems": MAX_NOTES, "items": {**_text(MESSAGE_CHARS), "minLength": 1}},
        "blocks": {
            "type": "array",
            "items": _closed(
                {
                    "kind": {"enum": list(BLOCK_KINDS)},
                    "text": _text(MAX_BLOCK_CHARS),
                    "level": {"type": "integer", "minimum": 1, "maximum": 6},
                    "path": {**_text(PATH_CHARS), "minLength": 1},
                    "record": {"type": "integer", "minimum": 1},
                    "page": _PAGE,
                    "region": _REGION,
                    "source": {"enum": list(BLOCK_SOURCES)},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "uncertain": {"type": "boolean"},
                    "sheet": {**_text(SHEET_NAME_CHARS), "minLength": 1},
                    "cell": {"type": "string", "pattern": CELL_REFERENCE.pattern},
                    "slide": _PAGE,
                    "object": {**_text(OBJECT_CHARS), "minLength": 1},
                    "part": {"enum": list(DOCUMENT_PARTS)},
                    "hidden": {"type": "boolean"},
                    "value_type": {"enum": list(VALUE_TYPES)},
                    "formula": {**_text(FORMULA_CHARS), "minLength": 1},
                    "cached": {"type": "boolean"},
                },
                ["kind", "text"],
            ),
        },
        "links": {
            "type": "array",
            "items": _closed(
                {
                    "url": {**_text(MAX_URL_CHARS), "minLength": 1},
                    "text": _text(LINK_TEXT_CHARS),
                    "block": {"type": "integer", "minimum": 1},
                },
                ["url", "text", "block"],
            ),
        },
        "nodes": {
            "type": "array",
            "items": _closed(
                {
                    "path": _text(PATH_CHARS),
                    "type": {"enum": list(NODE_TYPES)},
                    "count": {"type": "integer", "minimum": 0},
                },
                ["path", "type", "count"],
            ),
        },
        "columns": {"type": "array", "items": _text(COLUMN_CHARS)},
        "tables": {
            "type": "array",
            "items": _closed(
                {
                    "block": {"type": "integer", "minimum": 1},
                    "rows": {"type": "integer", "minimum": 1, "maximum": MAX_TABLE_EXTENT},
                    "columns": {"type": "integer", "minimum": 1, "maximum": MAX_TABLE_EXTENT},
                    "title": _text(METADATA_CHARS),
                    "complete": {"type": "boolean"},
                    "records": {"type": "boolean"},
                    "uncertain_rows": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                    "sheet": {"type": "boolean"},
                    "origin": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {"type": "integer", "minimum": 1, "maximum": MAX_TABLE_EXTENT},
                    },
                    "merges": {"type": "array", "items": {"type": "string", "pattern": CELL_RANGE.pattern}},
                    "cells": {
                        "type": "array",
                        "items": _closed(
                            {
                                "row": {"type": "integer", "minimum": 1},
                                "column": {"type": "integer", "minimum": 1},
                                "text": _text(MAX_BLOCK_CHARS),
                                "header": {"type": "boolean"},
                                "row_span": {"type": "integer", "minimum": 1, "maximum": MAX_SPAN},
                                "column_span": {"type": "integer", "minimum": 1, "maximum": MAX_SPAN},
                                "uncertain": {"type": "boolean"},
                                "region": _REGION,
                            },
                            ["row", "column", "text", "header", "row_span", "column_span", "uncertain"],
                        ),
                    },
                },
                ["block", "rows", "columns", "complete", "records", "uncertain_rows", "cells"],
            ),
        },
        "truncated": {"type": "boolean"},
        "listing_truncated": {"type": "boolean"},
        "page_failures": {
            "type": "array",
            "items": _closed(
                {"page": _PAGE, "code": {"enum": list(FAILURE_CODES)}, "message": _text(MESSAGE_CHARS)},
                ["page", "code", "message"],
            ),
        },
    },
    [
        "protocol",
        "status",
        "format",
        "metadata",
        "blocks",
        "links",
        "nodes",
        "columns",
        "tables",
        "truncated",
        "listing_truncated",
    ],
)
_INERT = ("macros", "ole_objects", "activex", "external_links", "data_connections", "embedded_fonts")
_COUNT = {"type": "integer", "minimum": 0, "maximum": 1 << 31}
_SHEET_NAME = {**_text(SHEET_NAME_CHARS), "minLength": 1}
_CELLS = {"type": "string", "pattern": CELL_RANGE.pattern}
_NAMED_RANGE = _closed(
    {"name": {**_text(METADATA_CHARS), "minLength": 1}, "sheet": _SHEET_NAME, "cells": _CELLS},
    ["name", "sheet", "cells"],
)
_OFFICE: dict[str, Any] = _closed(
    {
        "sections": {
            "type": "array",
            "items": _closed(
                {"level": {"type": "integer", "minimum": 1, "maximum": 6}, "title": _text(METADATA_CHARS)},
                ["level", "title"],
            ),
        },
        "paragraphs": _COUNT,
        "table_count": _COUNT,
        "comments": _COUNT,
        "tracked_changes": {"type": "boolean"},
        "sheets": {
            "type": "array",
            "items": _closed(
                {"name": _SHEET_NAME, "hidden": {"type": "boolean"}, "dimension": _CELLS}, ["name", "hidden"]
            ),
        },
        "named_ranges": {"type": "array", "items": _NAMED_RANGE},
        "tables": {"type": "array", "items": _NAMED_RANGE},
        "other_names": _COUNT,
        "charts": _COUNT,
        "pivots": _COUNT,
        "connections": _COUNT,
        "external_links": _COUNT,
        "slides": {
            "type": "array",
            "items": _closed(
                {"number": _PAGE, "title": _text(METADATA_CHARS), "hidden": {"type": "boolean"}}, ["number", "hidden"]
            ),
        },
        "media": _COUNT,
        "ole_objects": _COUNT,
        "notes": _COUNT,
        "inert": _closed({name: _COUNT for name in _INERT}, list(_INERT)),
    },
    ["inert"],
)
_INSPECTED: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "operation": {"const": "inspect"},
        "format": {"enum": list(BINARY_FORMATS)},
        "metadata": _closed({name: _text(METADATA_CHARS) for name in METADATA_FIELDS}, []),
        "counts": _closed({name: {"type": "integer", "minimum": 0, "maximum": 1 << 31} for name in COUNTS}, []),
        "image": {
            "oneOf": [
                {"type": "null"},
                _closed(
                    {
                        "width": {"type": "integer", "minimum": 1, "maximum": 1 << 31},
                        "height": {"type": "integer", "minimum": 1, "maximum": 1 << 31},
                        "mode": {**_text(32), "minLength": 1},
                        "dpi_x": {"type": "number", "exclusiveMinimum": 0, "maximum": 1 << 20},
                        "dpi_y": {"type": "number", "exclusiveMinimum": 0, "maximum": 1 << 20},
                        "color_space": {**_text(32), "minLength": 1},
                        "transparency": {"type": "boolean"},
                        "orientation": {"enum": list(ORIENTATION_NAMES)},
                        "metadata": {
                            "type": "array",
                            "items": _closed(
                                {"name": {**_text(128), "minLength": 1}, "value": _text(METADATA_VALUE_CHARS)},
                                ["name", "value"],
                            ),
                        },
                        "metadata_truncated": {"type": "boolean"},
                    },
                    ["width", "height", "mode"],
                ),
            ]
        },
        "encrypted": {"type": "boolean"},
        "repaired": {"type": "boolean"},
        "svg": _closed(
            {
                "styled": {"type": "boolean"},
                "external_references": {"type": "integer", "minimum": 0, "maximum": 1 << 31},
            },
            ["styled", "external_references"],
        ),
        "pages": {
            "type": "array",
            "items": _closed(
                {
                    "page": _PAGE,
                    "width": {"type": "number", "exclusiveMinimum": 0, "maximum": 1 << 20},
                    "height": {"type": "number", "exclusiveMinimum": 0, "maximum": 1 << 20},
                    "kind": {"enum": ["native", "scanned", "mixed"]},
                    "text_chars": {"type": "integer", "minimum": 0, "maximum": 1 << 31},
                },
                ["page", "width", "height", "kind", "text_chars"],
            ),
        },
        "outline": {
            "type": "array",
            "items": _closed(
                {
                    "level": {"type": "integer", "minimum": 1, "maximum": 64},
                    "title": _text(METADATA_CHARS),
                    "page": _PAGE,
                },
                ["level", "title", "page"],
            ),
        },
        "listing_truncated": {"type": "boolean"},
        "office": _OFFICE,
        "attachments": {
            "type": "array",
            "maxItems": MAX_ATTACHMENTS,
            "items": _closed(
                {
                    # A plain name: never a path, never hidden, so publishing it cannot place a file elsewhere.
                    "name": {**_text(NAME_CHARS), "minLength": 1, "pattern": "^[A-Za-z0-9_-][A-Za-z0-9._-]*$"},
                    "media_type": {"enum": list(ATTACHMENT_MEDIA_TYPES)},
                    "size": {"type": "integer", "minimum": 1},
                },
                ["name", "media_type", "size"],
            ),
        },
    },
    [
        "protocol",
        "status",
        "operation",
        "format",
        "metadata",
        "counts",
        "image",
        "encrypted",
        "repaired",
        "attachments",
    ],
)
_ATTACHMENT: dict[str, Any] = {
    # A plain name: never a path, never hidden, so publishing it cannot place a file elsewhere.
    "name": {**_text(NAME_CHARS), "minLength": 1, "pattern": "^[A-Za-z0-9_-][A-Za-z0-9._-]*$"},
    "media_type": {"enum": list(ATTACHMENT_MEDIA_TYPES)},
    "size": {"type": "integer", "minimum": 1},
}
_DIMENSION = {"type": "integer", "minimum": 0, "maximum": 1 << 31}
_RENDERED: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "operation": {"const": "render"},
        "attachments": {
            "type": "array",
            "maxItems": MAX_ATTACHMENTS,
            "items": _closed(
                {
                    **_ATTACHMENT,
                    "page": _PAGE,
                    "region": _REGION,
                    "dpi": {"type": "integer", "minimum": 1, "maximum": 1200},
                    "width": {**_DIMENSION, "minimum": 1},
                    "height": {**_DIMENSION, "minimum": 1},
                },
                ["name", "media_type", "size", "page", "region", "dpi", "width", "height"],
            ),
        },
    },
    ["protocol", "status", "operation", "attachments"],
)
_METADATA_NAMES = {"type": "array", "maxItems": 4, "items": {"enum": ["exif", "icc", "xmp", "dpi"]}}
_TRANSFORMED: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "operation": {"const": "transform"},
        "attachments": {
            "type": "array",
            "minItems": 1,
            "maxItems": 1,
            "items": _closed(
                {
                    **_ATTACHMENT,
                    "operation": {"enum": ["crop", "resize", "thumbnail", "rotate", "convert"]},
                    "format": {"enum": ["png", "jpeg", "webp", "tiff", "gif"]},
                    "width": {**_DIMENSION, "minimum": 1},
                    "height": {**_DIMENSION, "minimum": 1},
                    "frame": {"type": "integer", "minimum": 1, "maximum": 1 << 31},
                    "frames": {"type": "integer", "minimum": 1, "maximum": 1 << 31},
                    "source_format": {"enum": ["png", "jpeg", "webp", "tiff", "gif", "svg"]},
                    "orientation_applied": {"enum": list(ORIENTATION_NAMES)},
                    "region": {
                        "type": "array",
                        "minItems": 4,
                        "maxItems": 4,
                        "items": {"type": "integer", "minimum": 0, "maximum": 1 << 31},
                    },
                    "degrees": {"type": "number", "minimum": -(1 << 20), "maximum": 1 << 20},
                    "metadata_kept": _METADATA_NAMES,
                    "metadata_dropped": _METADATA_NAMES,
                    "composited_on": {"const": "white"},
                    "styled": {"type": "boolean"},
                    "external_references": {"type": "integer", "minimum": 0, "maximum": 1 << 31},
                },
                [
                    "name",
                    "media_type",
                    "size",
                    "operation",
                    "format",
                    "width",
                    "height",
                    "frame",
                    "frames",
                    "source_format",
                    "orientation_applied",
                    "metadata_kept",
                    "metadata_dropped",
                ],
            ),
        },
    },
    ["protocol", "status", "operation", "attachments"],
)
_PLACED = {
    "page": _PAGE,
    "region": _REGION,
    "label": {**_text(NAME_CHARS), "minLength": 1},
    "sheet": {**_text(SHEET_NAME_CHARS), "minLength": 1},
    "slide": _PAGE,
    "object": {**_text(OBJECT_CHARS), "minLength": 1},
}
# A PDF's image is placed on a page; an Office file's by the object that holds it.
_PLACEMENT = {
    "oneOf": [
        {
            "required": ["page", "region"],
            "not": {"anyOf": [{"required": [name]} for name in ("sheet", "slide", "object")]},
        },
        {"required": ["object"], "not": {"anyOf": [{"required": [name]} for name in ("page", "region")]}},
    ]
}
_MEDIA: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "operation": {"const": "media"},
        "attachments": {
            "type": "array",
            "maxItems": MAX_ATTACHMENTS,
            "items": {**_closed({**_ATTACHMENT, **_PLACED}, ["name", "media_type", "size"]), **_PLACEMENT},
        },
        "oversized": {"type": "array", "maxItems": MAX_ATTACHMENTS, "items": {**_closed(_PLACED, []), **_PLACEMENT}},
        "following": {"type": ["integer", "null"], "minimum": 0, "maximum": 1 << 31},
        "external": {"type": "array", "maxItems": MAX_ATTACHMENTS, "items": {**_text(MAX_URL_CHARS), "minLength": 1}},
        "notes": {"type": "array", "maxItems": MAX_NOTES, "items": {**_text(MESSAGE_CHARS), "minLength": 1}},
    },
    ["protocol", "status", "operation", "attachments", "oversized", "following"],
)
_CHECKED: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "operation": {"const": "check"},
        "images": {
            "type": "array",
            "maxItems": MAX_ATTACHMENTS,
            "items": _closed(
                {
                    "media_type": {"enum": [*ATTACHMENT_MEDIA_TYPES, None]},
                    "width": _DIMENSION,
                    "height": _DIMENSION,
                },
                ["media_type", "width", "height"],
            ),
        },
    },
    ["protocol", "status", "operation", "images"],
)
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
_DETECTED: dict[str, Any] = _closed(
    {
        "protocol": {"const": PROTOCOL_VERSION},
        "status": {"const": "ok"},
        "operation": {"const": "detect"},
        "format": {"enum": [*FORMATS, *BINARY_FORMATS]},
    },
    ["protocol", "status", "operation", "format"],
)
_VALIDATOR = Draft202012Validator(
    {"oneOf": [_OK, _INSPECTED, _DETECTED, _RENDERED, _MEDIA, _CHECKED, _TRANSFORMED, _ERROR]}
)
_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/tiff": (b"II*\x00", b"MM\x00*"),
    "image/gif": (b"GIF87a", b"GIF89a"),
}


def _signed(media_type: str, data: bytes) -> bool:
    if media_type == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return data.startswith(_SIGNATURES[media_type])


def _shape_within(value: object, depth_limit: int, value_limit: int) -> bool:
    """Whether ``value`` nests no deeper than ``depth_limit`` and holds at most ``value_limit`` values.

    A reply's ``blocks``, ``tables`` and rendered ``attachments`` may nest deeper, as ``_DEEPER`` says. Walked
    without recursion, and stopped at the value limit, so a hostile reply costs no more to refuse than a valid one
    costs to accept.
    """
    pending: list[tuple[object, int, int]] = [(value, 1, depth_limit)]
    seen = 0
    while pending:
        item, depth, limit = pending.pop()
        seen += 1
        if seen > value_limit:
            return False
        if isinstance(item, dict | list):
            if depth > limit:
                return False
            if depth == 1 and isinstance(item, dict):
                pending.extend((child, 2, limit + _DEEPER.get(key, 0)) for key, child in item.items())
                continue
            children = item.values() if isinstance(item, dict) else item
            pending.extend((child, depth + 1, limit) for child in children)
    return True


def _too_many_items(value: object, max_items: int) -> bool:
    if not isinstance(value, dict):
        return False
    blocks = value.get("blocks")
    if isinstance(blocks, list) and len(blocks) > MAX_BLOCKS:
        return True
    if any(
        isinstance(value.get(name), list) and len(value[name]) > max_items
        for name in ("links", "nodes", "columns", "page_failures", "pages", "outline")
    ):
        return True
    image = value.get("image")
    if isinstance(image, dict) and isinstance(image.get("metadata"), list) and len(image["metadata"]) > max_items:
        return True
    office = value.get("office")
    if isinstance(office, dict) and any(isinstance(item, list) and len(item) > max_items for item in office.values()):
        return True
    tables = value.get("tables")
    if not isinstance(tables, list):
        return False
    if len(tables) > max_items:
        return True
    cells = 0
    for table in tables:
        if isinstance(table, dict):
            for name in ("cells", "uncertain_rows"):
                listed = table.get(name)
                if isinstance(listed, list):
                    if name == "cells":
                        cells += len(listed)
                    elif len(listed) > max_items:
                        return True
    return cells > max_items


def _table_problem(tables: list[dict[str, Any]], block_list: list[dict[str, Any]]) -> str | None:
    """Why a table is inconsistent, if one is: a missing first block, or a cell or row outside its extent."""
    blocks = len(block_list)
    for table in tables:
        rows, columns = table["rows"], table["columns"]
        if table["block"] > blocks:
            return "a table names a block the reply does not have"
        if table.get("sheet") and (table["cells"] or table["records"]):
            return "a sheet table lists cells"
        if table.get("sheet") and block_list[table["block"] - 1]["kind"] != "cell":
            return "a sheet table does not start at a cell"
        if ("origin" in table or "merges" in table) and not table.get("sheet"):
            return "an origin or merges are on a table that is not a sheet's"
        if table["records"] and table["cells"]:
            return "a records table lists cells"
        if any(row > rows for row in table["uncertain_rows"]):
            return "an uncertain row is outside its table"
        for cell in table["cells"]:
            if cell["row"] + cell["row_span"] - 1 > rows or cell["column"] + cell["column_span"] - 1 > columns:
                return "a cell is outside its table"
    return None


def _block_problem(blocks: list[dict[str, Any]], links: list[dict[str, Any]]) -> str | None:
    """Why the blocks and links are inconsistent, if they are: fields a kind does not have, or a missing block."""
    last_record = 0
    for item in blocks:
        kind = item["kind"]
        if ("level" in item) != (kind == "heading"):
            return "a heading level is missing or on a block that is not a heading"
        if "path" in item and kind not in _PATH_KINDS:
            return "a path is on a block that has none"
        if "path" not in item and kind in _PATH_KINDS and not (kind == "value" and len(blocks) == 1):
            return "a value, element or attribute block has no path"
        if ("record" in item) != (kind == "record"):
            return "a record number is missing or on a block that is not a record"
        if kind == "cell":
            if "sheet" not in item or "cell" not in item or "cached" not in item:
                return "a cell block lacks its sheet, reference or stored state"
        elif any(name in item for name in _CELL_FIELDS):
            return "a cell's fields are on a block that is not a cell"
        if "slide" in item and "sheet" in item:
            return "a block is on both a slide and a sheet"
        if kind == "record":
            if item["record"] <= last_record:
                return "record numbers do not increase"
            last_record = item["record"]
        # Recognized text is always uncertain; its confidence is present when it was measured, as Tesseract's is,
        # and absent for a model's reading. The Tesseract provider refuses a reply that lacks it.
        if item.get("source") == "ocr" and not item.get("uncertain"):
            return "recognized text is not marked uncertain"
    if any(link["block"] > len(blocks) for link in links):
        return "a link names a block the reply does not have"
    return None


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [*value.keys(), *(text for item in value.values() for text in _strings(item))]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def document_bytes(document: Document) -> bytes:
    """``document`` as a worker's reply would carry it, in canonical JSON: sorted keys, no spaces, UTF-8.

    ``parse_reply`` accepts these bytes and gives back an equal document, so a stored document is checked by
    the same validator as a worker's reply.
    """
    blocks: list[dict[str, object]] = []
    for block in document.blocks:
        item: dict[str, object] = {"kind": block.kind, "text": block.text}
        if block.level is not None:
            item["level"] = block.level
        if block.path is not None:
            item["path"] = block.path
        if block.record is not None:
            item["record"] = block.record
        if block.page is not None:
            item["page"] = block.page
        if block.region is not None:
            item["region"] = list(block.region)
        if block.source != "native":
            item["source"] = block.source
        if block.confidence is not None:
            item["confidence"] = block.confidence
        if block.uncertain:
            item["uncertain"] = True
        for name in _OFFICE_FIELDS:
            if (field := getattr(block, name)) is not None:
                item[name] = field
        if block.hidden:
            item["hidden"] = True
        blocks.append(item)
    value = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": document.format,
        "metadata": dict(document.metadata),
        "blocks": blocks,
        "links": [{"url": link.url, "text": link.text, "block": link.block} for link in document.links],
        "nodes": [{"path": node.path, "type": node.type, "count": node.count} for node in document.nodes],
        "columns": list(document.columns),
        "tables": [_table_value(table) for table in document.tables],
        "truncated": document.truncated,
        "listing_truncated": document.listing_truncated,
    }
    if document.page is not None:
        value["page"] = document.page
    if document.notes:
        value["notes"] = list(document.notes)
    if document.page_failures:
        value["page_failures"] = [
            {"page": failure.page, "code": failure.code, "message": failure.message}
            for failure in document.page_failures
        ]
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _table_value(table: DocTable) -> dict[str, object]:
    value: dict[str, object] = {
        "block": table.block,
        "rows": table.rows,
        "columns": table.columns,
        "complete": table.complete,
        "records": table.records,
        "uncertain_rows": list(table.uncertain_rows),
        "cells": [_cell_value(cell) for cell in table.cells],
    }
    if table.title is not None:
        value["title"] = table.title
    if table.sheet:
        value["sheet"] = True
        value["origin"] = list(table.origin)
        value["merges"] = list(table.merges)
    return value


def _cell_value(cell: TableCell) -> dict[str, object]:
    value: dict[str, object] = {
        "row": cell.row,
        "column": cell.column,
        "text": cell.text,
        "header": cell.header,
        "row_span": cell.row_span,
        "column_span": cell.column_span,
        "uncertain": cell.uncertain,
    }
    if cell.region is not None:
        value["region"] = list(cell.region)
    return value


def _region(value: list[float] | None) -> tuple[float, float, float, float] | None:
    if value is None:
        return None
    x, y, width, height = value
    return (x, y, width, height)


def _block(item: dict[str, Any]) -> Block:
    return Block(
        item["kind"],
        item["text"],
        item.get("level"),
        item.get("path"),
        item.get("record"),
        page=item.get("page"),
        region=_region(item.get("region")),
        source=item.get("source", "native"),
        confidence=item.get("confidence"),
        uncertain=item.get("uncertain", False),
        sheet=item.get("sheet"),
        cell=item.get("cell"),
        slide=item.get("slide"),
        object=item.get("object"),
        part=item.get("part"),
        hidden=item.get("hidden", False),
        value_type=item.get("value_type"),
        formula=item.get("formula"),
        cached=item.get("cached"),
    )


Reply = Document | Inspected | Detected | Rendered | Media | Checked | Transformed | HostFailure


def parse_frame(frame: bytes, *, max_items: int) -> Reply:
    """Check a worker's reply frame and build the service's values from it; raises ``ProtocolViolation``."""
    raw, rest = split_reply(frame)
    reply, value = _checked(raw, max_items)
    if not isinstance(reply, Inspected | Rendered | Media | Transformed):
        if rest:
            raise ProtocolViolation("the reply has bytes after its object that it does not declare")
        return reply
    attachments: list[Attachment] = []
    offset = 0
    for item in value["attachments"]:
        data = rest[offset : offset + item["size"]]
        if len(data) != item["size"]:
            raise ProtocolViolation("the reply's attachments are shorter than declared")
        if not _signed(item["media_type"], data):
            raise ProtocolViolation(f"the attachment {item['name']!r} is not {item['media_type']}")
        attachments.append(Attachment(item["name"], item["media_type"], data))
        offset += item["size"]
    if offset != len(rest):
        raise ProtocolViolation("the reply has bytes after its attachments")
    return replace(reply, attachments=tuple(attachments))


def parse_reply(raw: bytes, *, max_items: int) -> Reply:
    """Check a worker's reply object and build the service's values from it; raises ``ProtocolViolation``.

    An inspection's attachments are left empty here: ``parse_frame`` reads them from the frame.
    """
    return _checked(raw, max_items)[0]


def _checked(raw: bytes, max_items: int) -> tuple[Reply, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ProtocolViolation("the reply is not UTF-8") from error
    try:
        value = json.loads(text)
    except ValueError as error:  # JSONDecodeError, and integers longer than Python converts
        raise ProtocolViolation("the reply is not JSON within the protocol's bounds") from error
    except RecursionError as error:
        raise ProtocolViolation("the reply nests too deeply") from error
    # Before anything whose cost grows with every item.
    if _too_many_items(value, max_items):
        raise ProtocolViolation("the reply lists more items than the limit")
    # Every JSON value takes at least one byte of the reply.
    if not _shape_within(value, MAX_DEPTH, len(raw) + 16):
        raise ProtocolViolation("the reply nests too deeply or holds values outside the protocol")
    if not _VALIDATOR.is_valid(value):
        raise ProtocolViolation("the reply does not have the protocol's shape")
    if any(_UNSAFE.search(item) for item in _strings(value)):
        raise ProtocolViolation("the reply contains control characters or unpaired surrogates")
    if value["status"] == "error":
        return HostFailure(cast(FailureCode, value["code"]), value["message"]), value
    if value.get("operation") == "detect":
        return Detected(value["format"]), value
    if value.get("operation") == "render":
        images = tuple(
            RenderedImage(item["page"], cast(Any, tuple(item["region"])), item["dpi"], item["width"], item["height"])
            for item in value["attachments"]
        )
        return Rendered(images), value
    if value.get("operation") == "media":

        def placed(item: dict[str, Any]) -> PlacedImage:
            region = cast(Any, tuple(item["region"])) if "region" in item else None
            return PlacedImage(
                item.get("page"),
                region,
                item.get("label"),
                sheet=item.get("sheet"),
                slide=item.get("slide"),
                object=item.get("object"),
            )

        return Media(
            tuple(placed(item) for item in value["attachments"]),
            tuple(placed(item) for item in value["oversized"]),
            value["following"],
            external=tuple(value.get("external", ())),
            notes=tuple(value.get("notes", ())),
        ), value
    if value.get("operation") == "transform":
        facts = {
            key: item for key, item in value["attachments"][0].items() if key not in ("name", "media_type", "size")
        }
        return Transformed(facts), value
    if value.get("operation") == "check":
        found = tuple(CheckedImage(item["media_type"], item["width"], item["height"]) for item in value["images"])
        return Checked(found), value
    if value.get("operation") == "inspect":
        inspected = Inspected(
            format=value["format"],
            metadata=dict(value["metadata"]),
            counts=dict(value["counts"]),
            image=dict(value["image"]) if value["image"] is not None else None,
            encrypted=value["encrypted"],
            repaired=value["repaired"],
            pages_detail=tuple(PageFact(**item) for item in value.get("pages", ())),
            outline=tuple(OutlineEntry(**item) for item in value.get("outline", ())),
            listing_truncated=value.get("listing_truncated", False),
            svg=dict(value["svg"]) if "svg" in value else None,
            office=dict(value["office"]) if "office" in value else None,
        )
        return inspected, value
    if problem := _block_problem(value["blocks"], value["links"]):
        raise ProtocolViolation(f"the reply's blocks are inconsistent: {problem}")
    if problem := _table_problem(value["tables"], value["blocks"]):
        raise ProtocolViolation(f"the reply's tables are inconsistent: {problem}")
    document = Document(
        format=value["format"],
        metadata=dict(value["metadata"]),
        blocks=tuple(_block(item) for item in value["blocks"]),
        links=tuple(DocLink(item["url"], item["text"], item["block"]) for item in value["links"]),
        nodes=tuple(Node(item["path"], item["type"], item["count"]) for item in value["nodes"]),
        columns=tuple(value["columns"]),
        truncated=value["truncated"],
        listing_truncated=value["listing_truncated"],
        tables=tuple(
            DocTable(
                block=item["block"],
                rows=item["rows"],
                columns=item["columns"],
                cells=tuple(TableCell(**{**cell, "region": _region(cell.get("region"))}) for cell in item["cells"]),
                title=item.get("title"),
                records=item["records"],
                uncertain_rows=tuple(item["uncertain_rows"]),
                complete=item["complete"],
                sheet=item.get("sheet", False),
                origin=cast(Any, tuple(item.get("origin", (1, 1)))),
                merges=tuple(item.get("merges", ())),
            )
            for item in value["tables"]
        ),
        page=value.get("page"),
        page_failures=tuple(
            PageFailure(item["page"], cast(FailureCode, item["code"]), item["message"])
            for item in value.get("page_failures", ())
        ),
        notes=tuple(value.get("notes", ())),
    )
    return document, value
