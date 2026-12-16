"""Plain text, CSV and TSV in the parser worker: paragraphs, a header and records (gates E-G03, E-G08)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from grenslan.extraction.document import DocumentBuilder, Malformed
from grenslan.extraction.plain import extract_delimited, extract_text
from grenslan.extraction.protocol import MAX_BLOCK_CHARS
from grenslan.extraction.replies import Block, Document, parse_reply

pytestmark = pytest.mark.gate("E-G03")

PAGES = Path(__file__).with_name("pages")


def parsed(builder: DocumentBuilder) -> Document:
    document = parse_reply(json.dumps(builder.reply()).encode(), max_items=100)
    assert isinstance(document, Document)
    return document


def text_document(text: str, output_bytes: int = 1 << 22) -> Document:
    builder = DocumentBuilder("text", output_bytes=output_bytes, max_items=100)
    extract_text(text, builder)
    return parsed(builder)


def delimited(text: str, delimiter: str = ",", output_bytes: int = 1 << 22) -> Document:
    builder = DocumentBuilder("csv" if delimiter == "," else "tsv", output_bytes=output_bytes, max_items=100)
    extract_delimited(text, builder, delimiter)
    return parsed(builder)


def test_golden_text_paragraphs() -> None:
    document = text_document((PAGES / "golden.txt").read_text())
    assert document.blocks == (
        Block("paragraph", "River gauging notes"),
        Block(
            "paragraph",
            "Discharge is the volume of water passing a cross-section per unit time.\n"
            "Field teams measure it with current meters.",
        ),
        Block("paragraph", "The velocity-area method divides the channel into sections."),
    )


def test_carriage_returns_and_whitespace_only_lines_separate_paragraphs() -> None:
    document = text_document("one\r\nline\r\n \t\r\ntwo\rthree\n\n\n\nfour")
    assert [block.text for block in document.blocks] == ["one\nline", "two\nthree", "four"]


def test_a_very_long_line_becomes_consecutive_blocks_without_loss() -> None:
    line = "w" * 200_000
    document = text_document(line)
    assert "".join(block.text for block in document.blocks) == line
    assert len(document.blocks) == -(-200_000 // MAX_BLOCK_CHARS)
    assert not document.truncated


def test_text_past_the_output_limit_is_truncated() -> None:
    document = text_document("para\n\n" * 100_000, output_bytes=200_000)
    assert document.truncated
    assert 0 < len(document.blocks) < 100_000


def test_golden_csv_header_and_records() -> None:
    document = delimited((PAGES / "golden.csv").read_text())
    assert document.columns == ("station", "date", "discharge_m3s", "notes")
    assert document.blocks == (
        Block("header", "station\tdate\tdischarge_m3s\tnotes"),
        Block("record", "USGS-01\t2026-03-14\t1.395\tcalm, clear", record=1),
        Block("record", "USGS-02\t2026-03-15\t2.010\twindy\nafternoon", record=2),
        Block("record", "USGS-03\t2026-03-16\t0.870", record=3),
    )


def test_golden_tsv() -> None:
    document = delimited((PAGES / "golden.tsv").read_text(), "\t")
    assert document.columns == ("station", "date", "discharge_m3s")
    assert [block.record for block in document.blocks] == [None, 1, 2]


def test_quoted_newlines_and_ragged_rows_are_records() -> None:
    document = delimited('a,b\n"x\ny",1,extra\nshort\n')
    assert document.blocks[1:] == (
        Block("record", "x\ny\t1\textra", record=1),
        Block("record", "short", record=2),
    )


def test_blank_rows_are_skipped() -> None:
    document = delimited("a\n1\n\n3\n")
    assert [(block.text, block.record) for block in document.blocks[1:]] == [("1", 1), ("3", 2)]


@pytest.mark.parametrize("text", ['a,b\n1,"unterminated\n', 'a,b\n1,"quoted"trailing\n'])
def test_bad_quoting_is_malformed(text: str) -> None:
    with pytest.raises(Malformed):
        delimited(text)


def test_a_huge_field_stays_within_bounds() -> None:
    document = delimited("a,b\n1," + "x" * 3_000_000 + "\n2,y\n", output_bytes=1 << 20)
    assert document.truncated
    assert all(len(block.text) <= MAX_BLOCK_CHARS for block in document.blocks)


def test_an_empty_file_has_no_blocks() -> None:
    document = delimited("")
    assert document.blocks == ()
    assert document.columns == ()


def test_records_are_numbered_without_blank_lines() -> None:
    document = delimited("\nh1,h2\n\na,b\n\n\nc,d\n")
    assert document.columns == ("h1", "h2")
    assert [(block.kind, block.record) for block in document.blocks] == [
        ("header", None),
        ("record", 1),
        ("record", 2),
    ]


def test_tsv_has_no_quoting() -> None:
    document = delimited('h1\th2\n"quoted start\tb\nc\t"d"\n', "\t")
    assert [block.text for block in document.blocks[1:]] == ['"quoted start\tb', 'c\t"d"']
