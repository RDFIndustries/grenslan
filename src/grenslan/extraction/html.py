"""HTML and XHTML extraction with Trafilatura, the reference extractor (AD-382). Runs only inside the parser worker.

Trafilatura is given the captured bytes, never a URL, so it fetches nothing;
it detects the encoding itself. Its XML output for the page's main content is
walked in document order into blocks: headings (``head`` with
``rend="hN"``), paragraphs, list items, table rows with their cells
tab-separated, code and quotes, each with the links (``ref``) inside it.
Each table is also kept as cells (``html_tables``).
Navigation, footers and other boilerplate are not main content and are left
out.
"""

from __future__ import annotations

import re

import trafilatura
from lxml import etree

from grenslan.extraction.document import DocumentBuilder, Unsupported, clean
from grenslan.extraction.html_tables import ExtractedTable, SourceTables

# Trafilatura's metadata attributes and the protocol's names for them. Its "filedate" is the time of extraction,
# not a fact about the page, so it is left out.
_METADATA = {
    "title": "title",
    "author": "author",
    "date": "date",
    "language": "language",
    "sitename": "site_name",
    "description": "description",
    # The page's own <link rel="canonical"> or og:url: a claim the page makes, never resolved or followed.
    "url": "canonical_url",
}
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
_KINDS = {"p": "paragraph", "quote": "quote", "code": "code"}


def _text(element: etree._Element, *, skip: str | None = None) -> str:
    """The element's text, without the text of descendants named ``skip``."""
    if skip is None:
        return "".join(element.itertext())
    parts = [element.text or ""]
    for child in element:
        if child.tag != skip:
            parts.append(_text(child, skip=skip))
        parts.append(child.tail or "")
    return "".join(parts)


def _refs(element: etree._Element, *, skip: str | None = None) -> list[etree._Element]:
    if skip is None:
        return list(element.iter("ref"))
    found = [element] if element.tag == "ref" else []
    for child in element:
        if child.tag != skip:
            found.extend(_refs(child, skip=skip))
    return found


def _add(builder: DocumentBuilder, kind: str, text: str, element: etree._Element, *, skip: str | None = None) -> bool:
    added = builder.add(kind, text, split=kind == "paragraph")
    if added:
        for ref in _refs(element, skip=skip):
            builder.link(ref.get("target"), "".join(ref.itertext()))
    return added


def _list(builder: DocumentBuilder, element: etree._Element) -> bool:
    for item in element.iterchildren("item"):
        if not _add(builder, "list_item", clean(_text(item, skip="list")), item, skip="list"):
            return False
        for nested in item.iterchildren("list"):
            if not _list(builder, nested):
                return False
    return True


def _walk(builder: DocumentBuilder, main: etree._Element, sources: SourceTables) -> None:
    for element in main:
        tag = element.tag
        if tag == "head":
            rend = element.get("rend") or ""
            level = int(rend[1]) if re.fullmatch(r"h[1-6]", rend) else 2
            added = builder.add("heading", clean(_text(element)), level=level)
        elif tag == "list":
            added = _list(builder, element)
        elif tag == "table":
            added = True
            table = ExtractedTable()
            for row in element.iter("row"):
                texts = [clean(_text(cell)) for cell in row.iterchildren("cell")]
                before = builder.block_count
                if not (added := _add(builder, "table_row", "\t".join(texts), row)):
                    break
                table.rows.append(texts)
                table.blocks.append(before + 1 if builder.block_count > before else None)
            if added:
                sources.add(builder, table)
        elif tag == "code":
            added = _add(builder, "code", _text(element).strip("\n"), element)
        else:
            added = _add(builder, _KINDS.get(tag, "paragraph"), clean(_text(element)), element)
        if not added:
            return


def extract_html(data: bytes, builder: DocumentBuilder) -> None:
    """Fill ``builder`` with one HTML or XHTML capture's metadata and main content; ``Unsupported`` if it has none."""
    output = trafilatura.extract(
        data,
        output_format="xml",
        include_links=True,
        include_formatting=True,
        include_tables=True,
        with_metadata=True,
        favor_recall=True,
    )
    if not output:
        raise Unsupported("no extractable content")
    document = etree.fromstring(output.encode(), _PARSER)
    builder.metadata(**{name: document.get(attribute) for attribute, name in _METADATA.items()})
    main = document.find("main")
    if main is not None:
        # The source is parsed again only for the spans of the tables the main content keeps.
        sources = SourceTables(data) if main.find(".//table") is not None else SourceTables(b"")
        _walk(builder, main, sources)
