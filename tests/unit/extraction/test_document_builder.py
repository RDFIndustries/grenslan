"""The worker's document builder: bounded blocks, links and nodes that the service always accepts (gate E-G08)."""

from __future__ import annotations

import json
import random

import pytest

from grenslan.extraction.document import DocumentBuilder
from grenslan.extraction.protocol import MAX_BLOCK_CHARS
from grenslan.extraction.replies import Block, Document, parse_reply

pytestmark = pytest.mark.gate("E-G08")


def builder(output_bytes: int = 1 << 20, max_items: int = 100) -> DocumentBuilder:
    return DocumentBuilder("text", output_bytes=output_bytes, max_items=max_items)


def parsed(built: DocumentBuilder, max_items: int = 100) -> Document:
    document = parse_reply(json.dumps(built.reply()).encode(), max_items=max_items)
    assert isinstance(document, Document)
    return document


def test_blocks_keep_their_text_and_fields() -> None:
    built = builder()
    built.add("heading", "Title", level=1)
    built.add("paragraph", "line one\n\tline two")
    built.link("https://example.test/", "a link")
    document = parsed(built)
    assert document.blocks == (Block("heading", "Title", level=1), Block("paragraph", "line one\n\tline two"))
    assert document.links[0].block == 2
    assert not document.truncated


def test_control_characters_are_replaced_and_empty_blocks_skipped() -> None:
    built = builder()
    built.add("paragraph", "a\x00b‮c\r")
    assert built.add("paragraph", "  \n ") is True
    assert parsed(built).blocks == (Block("paragraph", "a b c "),)


def test_a_long_paragraph_is_split() -> None:
    built = builder(output_bytes=1 << 22)
    text = "x" * (2 * MAX_BLOCK_CHARS + 5)
    built.add("paragraph", text, split=True)
    document = parsed(built)
    assert [len(block.text) for block in document.blocks] == [MAX_BLOCK_CHARS, MAX_BLOCK_CHARS, 5]
    assert "".join(block.text for block in document.blocks) == text
    assert not document.truncated


def test_a_long_value_is_cut_and_marked() -> None:
    built = builder(output_bytes=1 << 22)
    built.add("value", "y" * (MAX_BLOCK_CHARS + 1), path="/a")
    document = parsed(built)
    assert len(document.blocks[0].text) == MAX_BLOCK_CHARS
    assert document.truncated


def test_the_budget_stops_blocks_and_marks_truncated() -> None:
    built = builder(output_bytes=100_000)
    added = 0
    while built.add("paragraph", "z" * 1000):
        added += 1
    assert 10 < added < 100
    raw = json.dumps(built.reply(), ensure_ascii=False).encode()
    assert len(raw) <= 100_000
    assert parsed(built).truncated


def test_links_nodes_and_columns_beyond_max_items_mark_the_listing() -> None:
    for fill in (
        lambda b: [b.link(f"https://e.test/{n}", "") for n in range(4)],
        lambda b: [b.node(f"/{n}", "array", 0) for n in range(4)],
        lambda b: b.columns([str(n) for n in range(4)]),
    ):
        built = builder(max_items=3)
        built.add("paragraph", "p")
        fill(built)
        document = parsed(built, max_items=3)
        assert document.listing_truncated
        assert not document.truncated
        assert len(document.links) + len(document.nodes) + len(document.columns) == 3


def test_an_overlong_path_is_left_out_and_marked() -> None:
    built = builder()
    built.add("paragraph", "p")
    built.add("value", "1", path="/" + "k" * 5000)
    document = parsed(built)
    assert len(document.blocks) == 1
    assert document.truncated


def test_metadata_is_collapsed_and_cut() -> None:
    built = builder()
    built.metadata(title="  A\n  title ", author=None, description="d" * 3000)
    document = parsed(built)
    assert document.metadata == {"title": "A title", "description": "d" * 2048}
    assert document.truncated


def test_a_builder_reply_always_parses() -> None:
    generator = random.Random(7)  # noqa: S311 - a fixed seed for reproducible test documents, not secrecy
    alphabet = "ab \n\t<>&\"'\\\x00\x85‮\ud800é漢🙂"
    for _ in range(200):
        built = builder(output_bytes=generator.choice((2000, 20_000, 1 << 20)), max_items=5)
        for record in range(1, generator.randrange(30)):
            text = "".join(generator.choice(alphabet) for _ in range(generator.randrange(40)))
            kind = generator.choice(("heading", "paragraph", "value", "record", "code"))
            if kind == "heading":
                built.add(kind, text, level=generator.randrange(1, 7))
            elif kind == "value":
                built.add(kind, text, path=f"/{record}")
            elif kind == "record":
                built.add(kind, text, record=record)
            else:
                built.add(kind, text, split=True)
            if generator.random() < 0.3:
                built.link("https://e.test/" + text.strip()[:5], text)
        parsed(built, max_items=5)


def test_a_small_output_limit_still_carries_blocks() -> None:
    built = builder(output_bytes=16_384)
    built.metadata(title="T" * 2048)
    assert built.add("paragraph", "p" * 1000)
    raw = json.dumps(built.reply(), ensure_ascii=False).encode()
    assert len(raw) <= 16_384
    assert parsed(built).blocks


def test_metadata_counts_against_the_output_limit() -> None:
    built = builder(output_bytes=4096)
    built.metadata(title="é" * 2048, description="漢" * 2048)
    while built.add("paragraph", "x" * 100):
        pass
    assert len(json.dumps(built.reply(), ensure_ascii=False).encode()) <= 4096
    assert parsed(built).truncated


def test_an_overlong_url_is_a_listing_cut_not_lost_content() -> None:
    built = builder()
    built.add("paragraph", "p")
    built.link("https://e.test/" + "a" * 9000, "long")
    document = parsed(built)
    assert document.links == ()
    assert document.listing_truncated
    assert not document.truncated
