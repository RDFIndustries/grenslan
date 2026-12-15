"""Markdown parsing with markdown-it-py's CommonMark parser and its table rule. Runs only inside the parser worker.

The token stream becomes blocks in document order: headings with their
level, paragraphs, list items (a nested item is its own block), quotes,
fenced and indented code verbatim, table rows with their cells tab-separated
and HTML blocks as their source text. Inline markup is reduced to its text;
links are kept with the block they are in. markdown-it-py stops descending at
its nesting limit and leaves deeper content out, so reaching that limit marks
the document truncated.
"""

from __future__ import annotations

from markdown_it import MarkdownIt
from markdown_it.token import Token

from grenslan.extraction.document import DocumentBuilder

# The deepest nesting parsed, whatever max_recursion allows: markdown-it-py descends recursively.
MAX_NESTING = 64
_CONTAINERS = {"list_item_open": "list_item", "blockquote_open": "quote"}
_CLOSERS = {"list_item_close", "blockquote_close"}


def _inline(token: Token) -> tuple[str, list[tuple[str, str]]]:
    """An inline token's text, and its links as (URL, text) pairs."""
    parts: list[str] = []
    links: list[tuple[str, str]] = []
    open_link: tuple[str, int] | None = None
    for child in token.children or []:
        if child.type in ("text", "code_inline", "image"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append("\n")
        elif child.type == "link_open":
            open_link = (str(child.attrs.get("href", "")), len(parts))
        elif child.type == "link_close" and open_link is not None:
            href, start = open_link
            links.append((href, "".join(parts[start:])))
            open_link = None
    return "".join(parts), links


def extract_markdown(text: str, builder: DocumentBuilder, max_depth: int) -> None:
    nesting = min(max_depth, MAX_NESTING)
    tokens = MarkdownIt("commonmark", {"maxNesting": nesting}).enable("table").parse(text)
    if any(token.level >= nesting - 1 for token in tokens):
        builder.mark_truncated()
    containers: list[str] = []
    heading: int | None = None
    row: list[str] | None = None
    row_links: list[tuple[str, str]] = []
    for token in tokens:
        kind = token.type
        added = True
        if kind in _CONTAINERS:
            containers.append(_CONTAINERS[kind])
        elif kind in _CLOSERS:
            containers.pop()
        elif kind == "heading_open":
            heading = int(token.tag[1])
        elif kind == "heading_close":
            heading = None
        elif kind == "tr_open":
            row, row_links = [], []
        elif kind == "tr_close" and row is not None:
            added = _add(builder, "table_row", "\t".join(row), row_links)
            row = None
        elif kind == "inline":
            content, links = _inline(token)
            if row is not None:
                row.append(content.strip())
                row_links.extend(links)
            elif heading is not None:
                added = _add(builder, "heading", content.strip(), links, level=heading)
            else:
                block = containers[-1] if containers else "paragraph"
                added = _add(builder, block, content.strip(), links, split=block == "paragraph")
        elif kind in ("fence", "code_block"):
            added = builder.add("code", token.content.rstrip("\n"))
        elif kind == "html_block":
            added = builder.add("paragraph", token.content.strip(), split=True)
        if not added:
            return


def _add(
    builder: DocumentBuilder,
    kind: str,
    text: str,
    links: list[tuple[str, str]],
    *,
    level: int | None = None,
    split: bool = False,
) -> bool:
    if not builder.add(kind, text, level=level, split=split):
        return False
    if text.strip():
        for url, label in links:
            builder.link(url, label)
    return True
