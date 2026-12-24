"""The parser worker's side of a document reply: blocks, links, nodes and columns kept within the protocol's bounds.

Each parser fills a ``DocumentBuilder``. The builder replaces the characters
the service refuses, cuts or leaves out what is over a bound, stops adding
once the reply would pass the output limit, and records every such loss in
the reply's ``truncated`` flag, so that a well-behaved worker never sends a
reply the service would refuse and never hides that something was left out:
``truncated`` when content was lost, ``listing_truncated`` when links,
nodes or columns stopped at the item limit or a link's URL was too long to
list.
Runs only inside the parser worker.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import cast

from grenslan.extraction.protocol import (
    COLUMN_CHARS,
    FORMULA_CHARS,
    LINK_TEXT_CHARS,
    MAX_BLOCK_CHARS,
    MAX_BLOCKS,
    MAX_TABLE_EXTENT,
    MESSAGE_CHARS,
    METADATA_CHARS,
    OBJECT_CHARS,
    PATH_CHARS,
    PROTOCOL_VERSION,
)
from grenslan.search.urls import MAX_URL_CHARS

# The characters the service refuses in a reply (grenslan.extraction.replies), replaced here instead.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]")
_SPACE = re.compile(r"\s+")
# Room left for the reply's fixed fields; metadata, blocks, links, nodes and columns are charged as they are added.
_RESERVED_BYTES = 512


class ParseProblem(Exception):
    """A reason the worker answers with a failure instead of a document."""


class Malformed(ParseProblem):
    """The content is not valid in its format."""


class Unsupported(ParseProblem):
    """The content uses something this worker does not process."""


class LimitExceeded(ParseProblem):
    """The content needs more nesting or memory than the limits allow."""


class InvalidRequest(ParseProblem):
    """The request asks for something the content cannot give: a frame it does not have, a region off it."""


def clean(text: str | None) -> str:
    """``text`` with unsafe characters replaced and whitespace collapsed: for labels, not for block text."""
    return _SPACE.sub(" ", CONTROL.sub(" ", text or "")).strip()


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) + 1


class DocumentBuilder:
    """Collects one document for the reply, within the output and item limits."""

    def __init__(self, format: str, *, output_bytes: int, max_items: int, page: int | None = None) -> None:
        self.format = format
        self.page = page
        self._budget = max(0, output_bytes - _RESERVED_BYTES)
        self._max_items = max_items
        self._metadata: dict[str, str] = {}
        self._blocks: list[dict[str, object]] = []
        self._links: list[dict[str, object]] = []
        self._nodes: list[dict[str, object]] = []
        self._columns: list[str] = []
        self._tables: list[dict[str, object]] = []
        self._page_failures: list[dict[str, object]] = []
        self.notes: list[str] = []
        self._cells = 0
        self._held = 0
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
            if (text := self._cut(value, METADATA_CHARS)) and self._spend({name: text}):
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
        page: int | None = None,
        region: tuple[float, float, float, float] | None = None,
        source: str = "native",
        confidence: float | None = None,
        uncertain: bool = False,
        slide: int | None = None,
        shape: str | None = None,
        part: str | None = None,
        hidden: bool = False,
    ) -> bool:
        """Add a block; False once the reply is full. Text that is only whitespace adds nothing.

        A text longer than a block holds becomes several blocks when ``split``, and is cut otherwise.
        Recognized text (``source="ocr"``) is always uncertain.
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
            if page is not None:
                block["page"] = page
            if region is not None:
                block["region"] = [round(value, 2) for value in region]
            if source != "native":
                block["source"] = source
            if confidence is not None:
                block["confidence"] = confidence
            if uncertain or source != "native":
                block["uncertain"] = True
            if slide is not None:
                block["slide"] = slide
            if shape is not None:
                block["object"] = self._cut(shape, OBJECT_CHARS) or "object"
            if part is not None:
                block["part"] = part
            if hidden:
                block["hidden"] = True
            if len(self._blocks) >= MAX_BLOCKS or not self._spend(block):
                self.truncated = True
                self._full = True
                return False
            self._blocks.append(block)
        return True

    def cell_block(
        self,
        sheet: str,
        cell: str,
        text: str,
        *,
        value_type: str | None,
        formula: str | None,
        cached: bool,
        hidden: bool = False,
    ) -> bool:
        """Add a spreadsheet cell's block; False once the reply is full.

        Unlike ``add``, a cell with no text is added: a formula whose file stores no value is still a cell. Text
        longer than a block holds is cut.
        """
        text = CONTROL.sub(" ", text)
        if len(text) > MAX_BLOCK_CHARS:
            self.truncated = True
            text = text[:MAX_BLOCK_CHARS]
        block: dict[str, object] = {"kind": "cell", "text": text, "sheet": sheet, "cell": cell, "cached": cached}
        if value_type is not None:
            block["value_type"] = value_type
        if formula:
            formula = CONTROL.sub(" ", formula)
            if len(formula) > FORMULA_CHARS:
                self.truncated = True
                formula = formula[:FORMULA_CHARS]
            block["formula"] = formula
        if hidden:
            block["hidden"] = True
        if len(self._blocks) >= MAX_BLOCKS or not self._spend(block):
            self.truncated = True
            self._full = True
            return False
        self._blocks.append(block)
        return True

    @property
    def max_items(self) -> int:
        """The most items any one listing in the reply holds."""
        return self._max_items

    def hold(self, size: int) -> None:
        """Set ``size`` bytes of the reply aside for the sheet table added last, so a sheet cut short keeps it."""
        held = min(size, self._budget)
        self._budget -= held
        self._held += held

    def sheet_table(
        self, block: int, title: str, origin: tuple[int, int], rows: int, columns: int, merges: list[str]
    ) -> None:
        """A sheet's table: its cells are the ``cell`` blocks from block ``block`` (one-based) on.

        ``origin`` is the sheet row and column of its top-left cell. Merges past ``max_items`` are left out, and the
        listing is marked cut.
        """
        if not 0 < block <= len(self._blocks) or rows < 1 or columns < 1:
            return
        if rows > MAX_TABLE_EXTENT or columns > MAX_TABLE_EXTENT:
            # The cells are all read; only their grid is too large to describe as one table.
            self.notes.append(
                f"The sheet spans more than {MAX_TABLE_EXTENT} rows or columns; it is not returned as a table."
            )
            return
        if len(merges) > self._max_items:
            merges = merges[: self._max_items]
            self.listing_truncated = True
        table: dict[str, object] = {
            "block": block,
            "rows": rows,
            "columns": columns,
            "complete": True,
            "records": False,
            "uncertain_rows": [],
            "cells": [],
            "sheet": True,
            "origin": list(origin),
            "merges": merges,
        }
        if title := self._cut(title, METADATA_CHARS):
            table["title"] = title
        self._budget += self._held
        self._held = 0
        cost = _size(table)
        if cost <= self._budget:
            self._budget -= cost
            self._tables.append(table)
        else:
            self.truncated = True

    def page_failure(self, page: int, code: str, message: str) -> None:
        """A requested page that was not read: the reply still carries the pages that were."""
        failure = {"page": page, "code": code, "message": self._cut(message, MESSAGE_CHARS)}
        if len(self._page_failures) < self._max_items and self._spend(failure):
            self._page_failures.append(failure)
        else:
            self.truncated = True

    def link(self, url: str | None, text: str | None) -> None:
        """A link in the most recently added block."""
        target = clean(url)
        if not self._blocks or not target:
            return
        if len(target) > MAX_URL_CHARS or len(self._links) >= self._max_items:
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

    def table(
        self,
        block: int,
        title: str | None,
        rows: int,
        columns: int,
        cells: list[dict[str, object]],
        *,
        records: bool = False,
        uncertain_rows: tuple[int, ...] = (),
    ) -> None:
        """A table whose first row is block ``block`` (one-based). Cells past ``max_items`` in all are left out.

        A ``records`` table has no cells of its own: its rows are the CSV or TSV header and record blocks, and
        ``uncertain_rows`` names the rows whose cells cannot be told apart in those blocks. Past ``max_items``
        cells or uncertain rows the table is incomplete: what follows its last listed cell or row is not described.
        """
        if not 0 < block <= len(self._blocks) or rows < 1 or columns < 1:
            return
        if rows > MAX_TABLE_EXTENT or columns > MAX_TABLE_EXTENT:
            self.truncated = True
            return
        complete = True
        room = max(0, self._max_items - self._cells)
        if len(cells) > room:
            cells = cells[:room]
            complete = False
            self.listing_truncated = True
        if len(uncertain_rows) > self._max_items:
            uncertain_rows = uncertain_rows[: self._max_items]
            complete = False
            self.listing_truncated = True
        table: dict[str, object] = {
            "block": block,
            "rows": rows,
            "columns": columns,
            "complete": complete,
            "records": records,
            "uncertain_rows": list(uncertain_rows),
            "cells": cells,
        }
        if title := self._cut(title, METADATA_CHARS):
            table["title"] = title
        if self._spend(table):
            self._tables.append(table)
            self._cells += len(cells)

    def table_from_rows(
        self,
        block: int,
        title: str | None,
        rows: list[list[str]],
        *,
        header_rows: int = 0,
        uncertain: bool = True,
    ) -> None:
        """A table from rows of cell texts, one cell per position and no spans.

        ``uncertain`` marks every cell, for rows whose spans are not known, such as an extractor's grid that
        could not be matched to the source table.
        """
        cells = [
            self.cell(number, column, text, header=number <= header_rows, uncertain=uncertain)
            for number, row in enumerate(rows, start=1)
            for column, text in enumerate(row, start=1)
        ]
        self.table(block, title, len(rows), max((len(row) for row in rows), default=0), cells)

    def cell(
        self,
        row: int,
        column: int,
        text: str,
        *,
        header: bool = False,
        row_span: int = 1,
        column_span: int = 1,
        uncertain: bool = False,
        region: tuple[float, float, float, float] | None = None,
    ) -> dict[str, object]:
        cell: dict[str, object] = {
            "row": row,
            "column": column,
            "text": self._cut(text, MAX_BLOCK_CHARS),
            "header": header,
            "row_span": row_span,
            "column_span": column_span,
            "uncertain": uncertain,
        }
        if region is not None:
            cell["region"] = [round(value, 2) for value in region]
        return cell

    @property
    def cell_room(self) -> int:
        """The table cells the reply can still list."""
        return max(0, self._max_items - self._cells)

    @property
    def budget(self) -> int:
        """The bytes of reply still free for blocks, links, nodes and columns."""
        return self._budget

    @property
    def block_count(self) -> int:
        return len(self._blocks)

    def reply(self) -> dict[str, object]:
        reply: dict[str, object] = {
            "protocol": PROTOCOL_VERSION,
            "status": "ok",
            "format": self.format,
            "metadata": self._metadata,
            "blocks": self._blocks,
            "links": self._links,
            "nodes": self._nodes,
            "columns": self._columns,
            # In document order: a table nested in a cell is finished, and so listed, before the table holding it.
            "tables": sorted(self._tables, key=lambda table: cast(int, table["block"])),
            "truncated": self.truncated,
            "listing_truncated": self.listing_truncated,
        }
        if self.page is not None:
            reply["page"] = self.page
        if self._page_failures:
            reply["page_failures"] = self._page_failures
        if self.notes:
            reply["notes"] = self.notes
        return reply
