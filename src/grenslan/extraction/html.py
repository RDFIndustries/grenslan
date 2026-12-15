"""HTML extraction with Trafilatura, the reference extractor (AD-382). Runs only inside the parser worker.

Trafilatura is given the captured bytes, never a URL, so it fetches nothing;
it detects the encoding itself. Its XML output is read back for the main
content's headings (``head`` with ``rend="hN"``), links (``ref``) and
metadata. Every value is cut to the protocol's bounds and stripped of control
characters here, so that a well-behaved worker never sends a reply the
service would refuse; the service checks again regardless.
"""

from __future__ import annotations

import re

import trafilatura
from lxml import etree

from grenslan.extraction.protocol import (
    HEADING_CHARS,
    LINK_TEXT_CHARS,
    METADATA_CHARS,
    PROTOCOL_VERSION,
    unsupported,
)
from grenslan.search.urls import MAX_URL_CHARS

# Trafilatura's metadata attributes and the protocol's names for them. Its "filedate" is the time of extraction,
# not a fact about the page, so it is left out.
_METADATA = {
    "title": "title",
    "author": "author",
    "date": "date",
    "language": "language",
    "sitename": "site_name",
    "description": "description",
}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]+")
_SPACE = re.compile(r"\s+")
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _clean(text: str | None, max_chars: int) -> str:
    return _SPACE.sub(" ", _CONTROL.sub(" ", text or "")).strip()[:max_chars]


def extract_html(data: bytes, *, max_items: int) -> dict[str, object]:
    """The protocol reply for one HTML capture: metadata, headings and links of its main content."""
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
        return unsupported("no extractable content")
    document = etree.fromstring(output.encode(), _PARSER)
    metadata = {
        name: value
        for attribute, name in _METADATA.items()
        if (value := _clean(document.get(attribute), METADATA_CHARS))
    }
    headings: list[dict[str, object]] = []
    links: list[dict[str, object]] = []
    for element in document.iter("head", "ref"):
        if element.tag == "head" and len(headings) < max_items:
            rend = element.get("rend") or ""
            level = int(rend[1]) if re.fullmatch(r"h[1-6]", rend) else 2
            if text := _clean("".join(element.itertext()), HEADING_CHARS):
                headings.append({"level": level, "text": text})
        elif element.tag == "ref" and len(links) < max_items:
            url = _clean(element.get("target"), MAX_URL_CHARS + 1)
            if url and len(url) <= MAX_URL_CHARS:
                links.append({"url": url, "text": _clean("".join(element.itertext()), LINK_TEXT_CHARS)})
    main = document.find("main")
    text_chars = len(_SPACE.sub(" ", "".join(main.itertext())).strip()) if main is not None else 0
    return {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": "html",
        "metadata": metadata,
        "headings": headings,
        "links": links,
        "text_chars": text_chars,
    }
