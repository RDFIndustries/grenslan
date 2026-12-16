"""A capture's format from its content, and its text without guessing at the encoding (PC-041).

``detect`` looks only at the first ``PREFIX_BYTES``: binary signatures and
NUL bytes, then markup and a JSON start. Content cannot tell plain text,
Markdown, CSV and TSV apart reliably, so among those the declared media type
decides. Markup declared as HTML or XHTML is parsed as declared, and content
declared as JSON or XML is parsed as that format, so that content invalid in
it is malformed rather than quietly read as text. An undeclared JSON start
is only a candidate: the parser decides whether the content is JSON.
``declared_format`` is shared with the service, which compares the declared
and detected formats to report a mismatch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PREFIX_BYTES = 65536

_SIGNATURES = (
    (b"%PDF-", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
    (b"PK\x03\x04", "zip"),
)
_UTF8_BOM = b"\xef\xbb\xbf"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_DECLARED = {
    "text/html": "html",
    "application/xhtml+xml": "xhtml",
    "text/plain": "text",
    "text/markdown": "markdown",
    "text/x-markdown": "markdown",
    "application/json": "json",
    "application/xml": "xml",
    "text/xml": "xml",
    "text/csv": "csv",
    "text/tab-separated-values": "tsv",
}
_TEXT_FORMATS = frozenset({"text", "markdown", "csv", "tsv"})
# An XML declaration, comments and processing instructions that may come before a document's first element.
_PROLOG = re.compile(r"\s*(?:<\?.*?\?>|<!--.*?-->|\s)*", re.DOTALL)
_XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"


@dataclass(frozen=True, slots=True)
class Detection:
    format: str | None
    """The format to parse the content as, or None when the content is not text this worker processes."""
    binary: str | None = None
    """What the content is instead: pdf, png, jpeg, gif, webp, tiff, zip, svg, or binary when nothing more is known."""


def _parameters(media_type: str) -> tuple[str, dict[str, str]]:
    essence, *rest = media_type.split(";")
    parameters = {}
    for item in rest:
        name, _, value = item.partition("=")
        parameters[name.strip().lower()] = value.strip().strip('"')
    return essence.strip().lower(), parameters


def declared_format(media_type: str) -> str | None:
    """The native text format a media type declares, if any."""
    essence, _ = _parameters(media_type)
    if essence in _DECLARED:
        return _DECLARED[essence]
    if essence == "image/svg+xml":
        return None
    if essence.endswith("+json"):
        return "json"
    if essence.endswith("+xml"):
        return "xml"
    return None


def _prefix_text(prefix: bytes) -> str | None:
    """The prefix as text for looking at, or None if it holds NUL bytes outside UTF-16."""
    if prefix.startswith(_UTF16_BOMS):
        return prefix.decode("utf-16", "replace")
    if b"\x00" in prefix:
        return None
    return prefix.removeprefix(_UTF8_BOM).decode("utf-8", "replace")


def detect(data: bytes, media_type: str) -> Detection:
    """The format of ``data``, from its first ``PREFIX_BYTES`` and, among the text formats, its media type."""
    prefix = data[:PREFIX_BYTES]
    for signature, name in _SIGNATURES:
        if prefix.startswith(signature):
            return Detection(None, name)
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return Detection(None, "webp")
    text = _prefix_text(prefix)
    if text is None:
        return Detection(None, "binary")
    declared = declared_format(media_type)
    prolog = _PROLOG.match(text)
    start = text[prolog.end() if prolog else 0 :][:1024].lower()
    if start.startswith(("<!doctype html", "<html")):
        return Detection("xhtml" if _XHTML_NAMESPACE in start else "html")
    if start.startswith(("<svg", "<!doctype svg")):
        return Detection(None, "svg")
    if start.startswith("<") and declared in ("html", "xhtml"):
        return Detection(declared)
    has_declaration = text.lstrip().startswith("<?xml")
    if start.startswith("<") and (has_declaration or declared in ("xml", "xhtml")):
        return Detection("xml")
    if text.lstrip().startswith(("{", "[")) or declared == "json":
        return Detection("json")
    if declared == "xml":
        return Detection("xml")
    return Detection(declared if declared in _TEXT_FORMATS else "text")


def decode(data: bytes, media_type: str) -> str:
    """``data`` as text: by its byte order mark, else its declared charset, else UTF-8, all strict.

    Raises ``UnicodeDecodeError``, or ``LookupError`` for a charset Python does not know.
    """
    if data.startswith(_UTF8_BOM):
        return data[len(_UTF8_BOM) :].decode("utf-8")
    if data.startswith(_UTF16_BOMS):
        return data.decode("utf-16")
    charset = _parameters(media_type)[1].get("charset")
    return data.decode(charset or "utf-8")
