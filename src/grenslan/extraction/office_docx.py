"""DOCX reading in the parser worker: the body in order, then headers, footers, footnotes and endnotes (PC-045).

Paragraphs become headings, list items or paragraphs by their style: ``Title``
and ``Heading 1`` are level 1, ``Heading n`` is level ``n`` up to 6, and a
paragraph numbered directly or by its style is a list item. Text is read from
each paragraph's XML in document order, so tracked insertions are current text
and deleted or moved-away text is left out. A table is one ``table_row``
block per row, its cells joined by tabs, with spans from ``gridSpan`` and
``vMerge``; a table inside a cell is read after its row, and tables nested
deeper than ``max_depth`` are a limit. The parts after the body carry their
``part``. External hyperlinks become links, never fetched; comments are counted,
not read. The package was checked (``grenslan.extraction.office``) before this
module opens it, and python-docx's parser resolves no entities.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from typing import Any

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, clean
from grenslan.extraction.office import open_docx
from grenslan.extraction.protocol import MAX_SPAN, METADATA_CHARS

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_P, _TBL, _TR, _TC, _SDT, _SDT_CONTENT = (f"{_W}{name}" for name in ("p", "tbl", "tr", "tc", "sdt", "sdtContent"))
_CUSTOM_XML = f"{_W}customXml"
_T, _TAB, _BR, _CR = (f"{_W}{name}" for name in ("t", "tab", "br", "cr"))
_REMOVED = frozenset({f"{_W}del", f"{_W}moveFrom"})
_REVISIONS = (f"{_W}ins", f"{_W}del", f"{_W}moveFrom", f"{_W}moveTo")
_HYPERLINK = f"{_W}hyperlink"
_VAL = f"{_W}val"
_HEADING = re.compile(r"^heading ([1-9])$", re.IGNORECASE)
_NOTE_SKIPPED = frozenset({"separator", "continuationSeparator", "continuationNotice"})
_RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
TRACKED = "The document has tracked changes: inserted text is read as current text and deleted text is left out."
_STYLE_CHAIN = 64


class _Styles:
    """Which styles make a heading, and of what level, and which number their paragraphs."""

    def __init__(self, document: Any) -> None:
        self._names: dict[str, str] = {}
        based: dict[str, str] = {}
        numbered: set[str] = set()
        for style in document.styles.element.iterchildren(f"{_W}style"):
            style_id = style.get(f"{_W}styleId")
            if not style_id:
                continue
            name = style.find(f"{_W}name")
            self._names[style_id] = name.get(_VAL, "") if name is not None else ""
            parent = style.find(f"{_W}basedOn")
            if parent is not None and parent.get(_VAL):
                based[style_id] = parent.get(_VAL)
            properties = style.find(f"{_W}pPr")
            if properties is not None and _numbers(properties):
                numbered.add(style_id)
        self._numbered: set[str] = set()
        for style_id in self._names:
            current: str | None = style_id
            for _ in range(_STYLE_CHAIN):  # A style chain is short; a cycle or a hostile depth is cut here.
                if current is None:
                    break
                if current in numbered:
                    self._numbered.add(style_id)
                    break
                current = based.get(current)

    def level(self, style_id: str | None) -> int | None:
        name = self._names.get(style_id or "", "")
        if name.lower() == "title":
            return 1
        if found := _HEADING.match(name):
            return min(int(found.group(1)), 6)
        return None

    def numbered(self, style_id: str | None) -> bool:
        return (style_id or "") in self._numbered


def _numbers(properties: Any) -> bool:
    numbering = properties.find(f"{_W}numPr")
    if numbering is None:
        return False
    number = numbering.find(f"{_W}numId")
    return number is None or number.get(_VAL) != "0"


def _style_of(paragraph: Any) -> str | None:
    properties = paragraph.find(f"{_W}pPr")
    if properties is None:
        return None
    style = properties.find(f"{_W}pStyle")
    return style.get(_VAL) if style is not None else None


def _removed(element: Any, stop: Any) -> bool:
    """Whether ``element`` is inside deleted or moved-away content, looking no further up than ``stop``."""
    for ancestor in element.iterancestors():
        if ancestor is stop:
            return False
        if ancestor.tag in _REMOVED:
            return True
    return False


def text_of(element: Any) -> str:
    """The current text of a paragraph or hyperlink: its runs' text, tabs and breaks, without deleted text."""
    pieces = []
    for item in element.iter(_T, _TAB, _BR, _CR):
        if _removed(item, element):
            continue
        if item.tag == _T:
            pieces.append(item.text or "")
        else:
            pieces.append("\t" if item.tag == _TAB else "\n")
    return "".join(pieces)


def _flattened(container: Any) -> Iterator[Any]:
    """The block-level children of ``container``, with content controls and custom XML wrappers opened."""
    pending = [container.iterchildren()]
    while pending:
        child = next(pending[-1], None)
        if child is None:
            pending.pop()
            continue
        if child.tag == _SDT:
            content = child.find(_SDT_CONTENT)
            if content is not None:
                pending.append(content.iterchildren())
        elif child.tag == _CUSTOM_XML:
            pending.append(child.iterchildren())
        elif isinstance(child.tag, str):
            yield child


def _span(cell: Any) -> tuple[int, str | None]:
    """A cell's column span and its vertical merge: None, ``restart`` or ``continue``."""
    properties = cell.find(f"{_W}tcPr")
    if properties is None:
        return 1, None
    span = 1
    grid = properties.find(f"{_W}gridSpan")
    if grid is not None:
        try:
            span = max(1, min(int(grid.get(_VAL, "1")), MAX_SPAN))
        except ValueError:
            span = 1
    merge = properties.find(f"{_W}vMerge")
    if merge is None:
        return span, None
    return span, "restart" if merge.get(_VAL) == "restart" else "continue"


def _skipped_columns(row: Any) -> int:
    properties = row.find(f"{_W}trPr")
    before = properties.find(f"{_W}gridBefore") if properties is not None else None
    try:
        return max(0, min(int(before.get(_VAL, "0")), MAX_SPAN)) if before is not None else 0
    except ValueError:
        return 0


def _is_header(row: Any) -> bool:
    properties = row.find(f"{_W}trPr")
    return properties is not None and properties.find(f"{_W}tblHeader") is not None


class _Reader:
    """Reads one part's containers into the builder: the body, a header, a footer or a note."""

    def __init__(self, builder: DocumentBuilder, styles: _Styles, rels: Any, part: str | None, max_depth: int):
        self._builder = builder
        self._styles = styles
        self._rels = rels
        self._part = part
        self._max_depth = max_depth
        self.full = False

    def read(self, container: Any) -> None:
        stack: list[Iterator[tuple[Any, int]]] = [self._container(container, 0)]
        while stack and not self.full:
            found = next(stack[-1], None)
            if found is None:
                stack.pop()
                continue
            table, depth = found
            if depth > self._max_depth:
                raise LimitExceeded(f"the document's tables nest deeper than {self._max_depth} levels")
            stack.append(self._table(table, depth))

    def _container(self, container: Any, depth: int) -> Iterator[tuple[Any, int]]:
        for child in _flattened(container):
            if self.full:
                return
            if child.tag == _P:
                self._paragraph(child)
            elif child.tag == _TBL:
                yield child, depth + 1

    def _paragraph(self, paragraph: Any) -> None:
        style = _style_of(paragraph)
        level = self._styles.level(style)
        properties = paragraph.find(f"{_W}pPr")
        listed = (properties is not None and _numbers(properties)) or self._styles.numbered(style)
        kind = "heading" if level is not None else "list_item" if listed else "paragraph"
        before = self._builder.block_count
        if not self._builder.add(kind, text_of(paragraph).strip(), level=level, part=self._part, split=True):
            self.full = True
        if self._builder.block_count > before:
            for link in paragraph.iter(_HYPERLINK):
                if _removed(link, paragraph):
                    continue
                relationship = self._rels.get(link.get(_R_ID, "")) if link.get(_R_ID) else None
                if relationship is not None and relationship.is_external:
                    self._builder.link(relationship.target_ref, text_of(link))

    def _table(self, table: Any, depth: int) -> Iterator[tuple[Any, int]]:
        rows = [child for child in _flattened(table) if child.tag == _TR]
        laid: list[list[tuple[int, int, str | None, str, list[Any]]]] = []
        for row in rows:
            column = _skipped_columns(row)
            cells = []
            for cell in _flattened(row):
                if cell.tag != _TC:
                    continue
                span, merge = _span(cell)
                children = list(_flattened(cell))
                texts = (text_of(child).strip() for child in children if child.tag == _P)
                text = "\n".join(text for text in texts if text)
                nested = [child for child in children if child.tag == _TBL]
                cells.append((column, span, merge, text, nested))
                column += span
            laid.append(cells)
        width = max((column + span for cells in laid for column, span, *_ in cells), default=0)
        first: int | None = None
        listed = []
        for number, (row, cells) in enumerate(zip(rows, laid, strict=True), start=1):
            header = _is_header(row)
            for column, span, merge, text, _ in cells:
                if merge == "continue":
                    continue
                down = 1
                if merge == "restart":
                    for below in laid[number:]:
                        if not any(item[0] == column and item[2] == "continue" for item in below):
                            break
                        down += 1
                listed.append(
                    self._builder.cell(
                        number, column + 1, text, header=header, row_span=min(down, MAX_SPAN), column_span=span
                    )
                )
            before = self._builder.block_count
            row_text = "\t".join(text for _, _, merge, text, _ in cells if merge != "continue")
            if not self._builder.add("table_row", row_text, part=self._part, split=True):
                self.full = True
            if first is None and self._builder.block_count > before:
                first = before + 1
            if self.full:
                break
            for _, _, _, _, nested in cells:
                for inner in nested:
                    yield inner, depth + 1
        if first is not None and rows and width:
            self._builder.table(first, None, len(rows), width, listed)


def _related(part: Any, kind: str) -> Any | None:
    for relationship in part.rels.values():
        if relationship.reltype == _RELATIONSHIPS + kind and not relationship.is_external:
            return relationship.target_part
    return None


def _xml_of(part: Any) -> Any:
    from docx.oxml import parse_xml

    return parse_xml(part.blob)


def _open(body: bytes) -> Any:
    try:
        return open_docx(io.BytesIO(body))
    except (KeyError, ValueError) as error:
        raise Malformed("the DOCX file's structure could not be read") from error


def _comment_count(document: Any) -> int:
    part = _related(document.part, "comments")
    return 0 if part is None else sum(1 for _ in _xml_of(part).iterchildren(f"{_W}comment"))


def read_docx(body: bytes, builder: DocumentBuilder, max_depth: int) -> None:
    """Fill ``builder`` with the DOCX in ``body``: the body, then each header, footer, footnote and endnote."""
    document = _open(body)
    styles = _Styles(document)
    revised = False
    body_element = document.element.body
    reader = _Reader(builder, styles, document.part.rels, None, max_depth)
    reader.read(body_element)
    revised = revised or next(body_element.iter(*_REVISIONS), None) is not None
    seen: set[str] = set()
    for kind in ("header", "footer"):
        for section in document.sections:
            for name in (kind, f"first_page_{kind}", f"even_page_{kind}"):
                if reader.full:
                    break
                found = getattr(section, name)
                if found.is_linked_to_previous:
                    continue
                part = found.part
                if str(part.partname) in seen:
                    continue
                seen.add(str(part.partname))
                reader = _Reader(builder, styles, part.rels, kind, max_depth)
                reader.read(found._element)
                revised = revised or next(found._element.iter(*_REVISIONS), None) is not None
    for kind in ("footnote", "endnote"):
        part = _related(document.part, f"{kind}s")
        if part is None or reader.full:
            continue
        notes = _xml_of(part)
        for note in notes.iterchildren(f"{_W}{kind}"):
            if note.get(f"{_W}type") in _NOTE_SKIPPED:
                continue
            reader = _Reader(builder, styles, part.rels, kind, max_depth)
            reader.read(note)
            if reader.full:
                break
        revised = revised or next(notes.iter(*_REVISIONS), None) is not None
    if revised:
        builder.notes.append(TRACKED)
    if comments := _comment_count(document):
        builder.notes.append(f"The document has {comments} comments; they are not read.")


def docx_outline(body: bytes, max_items: int) -> dict[str, object]:
    """The DOCX's headings as sections in order, up to ``max_items``, with its paragraph, table and comment counts
    and whether it has tracked changes."""
    document = _open(body)
    styles = _Styles(document)
    element = document.element.body
    sections: list[dict[str, object]] = []
    truncated = False
    paragraphs = 0
    for paragraph in element.iter(_P):
        paragraphs += 1
        level = styles.level(_style_of(paragraph))
        if level is None:
            continue
        if len(sections) >= max_items:
            truncated = True
            continue
        sections.append({"level": level, "title": clean(text_of(paragraph))[:METADATA_CHARS]})
    outline: dict[str, object] = {
        "sections": sections,
        "paragraphs": paragraphs,
        "table_count": sum(1 for _ in element.iter(_TBL)),
        "comments": _comment_count(document),
        "tracked_changes": next(element.iter(*_REVISIONS), None) is not None,
    }
    if truncated:
        outline["listing_truncated"] = True
    return outline
