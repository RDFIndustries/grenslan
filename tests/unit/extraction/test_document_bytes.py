"""The stored form of a parsed document: canonical bytes that the worker-reply validator accepts unchanged."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_parser_dispatch import document

from grenslan.extraction.protocol import MAX_BLOCKS
from grenslan.extraction.replies import Block, Document, document_bytes, parse_reply

PAGES = Path(__file__).with_name("pages")
GOLDEN = [
    ("golden-article.html", "text/html"),
    ("golden.txt", "text/plain"),
    ("golden.md", "text/markdown"),
    ("golden.csv", "text/csv"),
    ("golden.tsv", "text/tab-separated-values"),
    ("golden.json", "application/json"),
    ("golden.xml", "application/xml"),
]


@pytest.mark.parametrize(("name", "media_type"), GOLDEN)
def test_document_bytes_round_trip(name: str, media_type: str) -> None:
    parsed = document((PAGES / name).read_bytes(), media_type)
    assert parse_reply(document_bytes(parsed), max_items=MAX_BLOCKS) == parsed


def test_document_bytes_are_canonical() -> None:
    parsed = Document("text", {"title": "T", "author": "A"}, (Block("paragraph", "é and 漢"),), (), (), (), False)
    raw = document_bytes(parsed)
    assert raw == document_bytes(parsed)
    assert b" " not in raw.replace("é and 漢".encode(), b"")
    value = json.loads(raw)
    assert list(value) == sorted(value)
    assert list(value["metadata"]) == ["author", "title"]
    assert "é and 漢".encode() in raw
