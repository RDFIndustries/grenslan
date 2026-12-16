"""The parser worker's side of a document reply: blocks, links, nodes and columns kept within the protocol's bounds.

Each parser fills a ``DocumentBuilder``. The builder replaces the characters
the service refuses, cuts or leaves out what is over a bound, stops adding
once the reply would pass the output limit, and records every such loss in
the reply's ``truncated`` flag, so that a well-behaved worker never sends a
reply the service would refuse and never hides that something was left out:
``truncated`` when content was lost, ``listing_truncated`` when links,
nodes or columns stopped at the item limit.
Runs only inside the parser worker.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from grenslan.extraction.protocol import (
    COLUMN_CHARS,
    LINK_TEXT_CHARS,
    MAX_BLOCK_CHARS,
    MAX_BLOCKS,
    METADATA_CHARS,
    PATH_CHARS,
    PROTOCOL_VERSION,
)
from grenslan.search.urls import MAX_URL_CHARS

# The characters the service refuses in a reply (grenslan.extraction.replies), replaced here instead.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_SPACE = re.compile(r"\s+")
# Room left for the reply's fixed fields and its metadata: six values of up to 2,048 characters of up to four
# bytes each, with their names.
_RESERVED_BYTES = 65536


class ParseProblem(Exception):
    """A reason the worker answers with a failure instead of a document."""


class Malformed(ParseProblem):
    """The content is not valid in its format."""


class Unsupported(ParseProblem):
    """The content uses something this worker does not process."""


class LimitExceeded(ParseProblem):
    """The content needs more nesting or memory than the limits allow."""


def clean(text: str | None) -> str:
    """``text`` with unsafe characters replaced and whitespace collapsed: for labels, not for block text."""
    return _SPACE.sub(" ", CONTROL.sub(" ", text or "")).strip()


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) + 1


class DocumentBuilder:
    """Collects one document for the reply, within the output and item limits."""

    def __init__(self, format: str, *, output_bytes: int, max_items: int) -> None:
        self.format = format
        self._budget = max(0, output_bytes - _RESERVED_BYTES)
        self._max_items = max_items
        self._metadata: dict[str, str] = {}
        self._blocks: list[dict[str, object]] = []
        self._links: list[dict[str, object]] = []
        self._nodes: list[dict[str, object]] = []
        self._columns: list[str] = []
        self.truncated = False
        self.listing_truncated = False
        self._full = False

    def mark_truncated(self) -> None:
        self.truncated = True

    def _spend(self, value: object) -> bool:
        cost = _size(value)
        if self._full or cost > self._budget:
            self._full = True
            self.truncated = True
            return False
        self._budget -= cost
        return True

    def _cut(self, text: str | None, max_chars: int) -> str:
        whole = clean(text)
        if len(whole) > max_chars:
            self.truncated = True
        return whole[:max_chars]

    def metadata(self, **fields: str | None) -> None:
        for name, value in fields.items():
            if text := self._cut(value, METADATA_CHARS):
                self._metadata[name] = text

    def add(
        self,
        kind: str,
        text: str,
        *,
        level: int | None = None,
        path: str | None = None,
        record: int | None = None,
        split: bool = False,
    ) -> bool:
        """Add a block; False once the reply is full. Text that is only whitespace adds nothing.

        A text longer than a block holds becomes several blocks when ``split``, and is cut otherwise.
        """
        text = CONTROL.sub(" ", text)
        if path is not None:
            path = CONTROL.sub(" ", path)
        if not text.strip():
            return not self._full
        if path is not None and not 0 < len(path) <= PATH_CHARS:
            self.truncated = True
            return not self._full
        pieces = [text[start : start + MAX_BLOCK_CHARS] for start in range(0, len(text), MAX_BLOCK_CHARS)]
        if not split and len(pieces) > 1:
            self.truncated = True
            pieces = pieces[:1]
        for piece in pieces:
            block: dict[str, object] = {"kind": kind, "text": piece}
            if level is not None:
                block["level"] = level
            if path is not None:
                block["path"] = path
            if record is not None:
                block["record"] = record
            if len(self._blocks) >= MAX_BLOCKS or not self._spend(block):
                self.truncated = True
                self._full = True
                return False
            self._blocks.append(block)
        return True

    def link(self, url: str | None, text: str | None) -> None:
        """A link in the most recently added block."""
        target = clean(url)
        if not self._blocks or not target:
            return
        if len(target) > MAX_URL_CHARS:
            self.truncated = True
            return
        if len(self._links) >= self._max_items:
            self.listing_truncated = True
            return
        link = {"url": target, "text": self._cut(text, LINK_TEXT_CHARS), "block": len(self._blocks)}
        if self._spend(link):
            self._links.append(link)

    def node(self, path: str, type: str, count: int) -> None:
        """A container in the document's hierarchy; the root's path is empty."""
        if len(path) > PATH_CHARS:
            self.truncated = True
            return
        if len(self._nodes) >= self._max_items:
            self.listing_truncated = True
            return
        node = {"path": CONTROL.sub(" ", path), "type": type, "count": count}
        if self._spend(node):
            self._nodes.append(node)

    def columns(self, names: Iterable[str]) -> None:
        for name in names:
            if len(self._columns) >= self._max_items:
                self.listing_truncated = True
                return
            column = self._cut(name, COLUMN_CHARS)
            if not self._spend(column):
                return
            self._columns.append(column)

    @property
    def budget(self) -> int:
        """The bytes of reply still free for blocks, links, nodes and columns."""
        return self._budget

    @property
    def block_count(self) -> int:
        return len(self._blocks)

    def reply(self) -> dict[str, object]:
        return {
            "protocol": PROTOCOL_VERSION,
            "status": "ok",
            "format": self.format,
            "metadata": self._metadata,
            "blocks": self._blocks,
            "links": self._links,
            "nodes": self._nodes,
            "columns": self._columns,
            "truncated": self.truncated,
            "listing_truncated": self.listing_truncated,
        }
