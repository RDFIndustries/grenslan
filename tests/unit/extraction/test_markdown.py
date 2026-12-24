"""Markdown in the parser worker, through markdown-it-py's CommonMark parser (gates E-G03, E-G08)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from grenslan.extraction.document import DocumentBuilder
from grenslan.extraction.markdown import extract_markdown
from grenslan.extraction.replies import Block, Document, parse_reply

pytestmark = pytest.mark.gate("E-G03")

PAGES = Path(__file__).with_name("pages")


def document(text: str, max_depth: int = 100) -> Document:
    builder = DocumentBuilder("markdown", output_bytes=1 << 22, max_items=100)
    extract_markdown(text, builder, max_depth)
    parsed = parse_reply(json.dumps(builder.reply()).encode(), max_items=100)
    assert isinstance(parsed, Document)
    return parsed


def test_golden_markdown_blocks() -> None:
    found = document((PAGES / "golden.md").read_text())
    assert found.blocks == (
        Block("heading", "Measuring River Flow", level=1),
        Block(
            "paragraph",
            "River discharge is the volume of water that passes a cross-section per unit time.\n"
            "See the ISO 748 standard.",
        ),
        Block("heading", "The velocity-area method", level=2),
        Block("list_item", "Measure the width of each section."),
        Block("list_item", "Use a tape across the channel."),
        Block("list_item", "Measure the depth at the midpoint."),
        Block("quote", "Field teams repeat each measurement twice."),
        Block("code", "q = sum(width * depth * velocity for width, depth, velocity in sections)"),
        Block("heading", "Worked example", level=2),
        Block("table_row", "Section\tDepth (m)"),
        Block("table_row", "1\t0.4"),
        Block("table_row", "2\t0.8"),
        Block("paragraph", "More in the examples note."),
    )
    assert not found.truncated


def test_golden_markdown_links_name_their_blocks() -> None:
    found = document((PAGES / "golden.md").read_text())
    assert [(link.url, link.text, link.block) for link in found.links] == [
        ("https://example.test/standards/iso-748", "ISO 748 standard", 2),
        ("/notes/discharge-examples", "examples", 13),
    ]


def test_indented_code_inline_code_and_images_keep_their_text() -> None:
    found = document("Use `q` here ![a gauge](g.png).\n\n    indented()\n    code()\n")
    assert found.blocks == (Block("paragraph", "Use q here a gauge."), Block("code", "indented()\ncode()"))


def test_html_blocks_are_kept_as_their_source_text() -> None:
    assert document("<div>raw <b>markup</b></div>\n").blocks == (Block("paragraph", "<div>raw <b>markup</b></div>"),)


def test_nesting_beyond_the_limit_is_truncated_not_lost_silently() -> None:
    found = document(">" * 50 + " deep text\n\nafter\n", max_depth=10)
    assert found.truncated
    assert found.blocks[-1] == Block("paragraph", "after")


def test_text_is_not_rewritten() -> None:
    found = document("Keep *emphasis* and **strong** as words; keep 2 < 3 & 4 > 1.\n")
    assert found.blocks == (Block("paragraph", "Keep emphasis and strong as words; keep 2 < 3 & 4 > 1."),)
