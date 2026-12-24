"""DOCX reading in the parser worker: structure in order, tracked changes as current text, parts after the body."""

from __future__ import annotations

import pytest
from binary_fixtures import docm_file, docx_nested_tables, docx_rich

from grenslan.extraction.document import DocumentBuilder, LimitExceeded
from grenslan.extraction.office_docx import docx_outline, read_docx


def _read(body: bytes, max_depth: int = 16) -> dict[str, object]:
    builder = DocumentBuilder("docx", output_bytes=1 << 20, max_items=1000)
    read_docx(body, builder, max_depth)
    return builder.reply()


def _blocks(reply: dict[str, object]) -> list[dict[str, object]]:
    return reply["blocks"]  # type: ignore[return-value]


def test_headings_lists_and_paragraphs_in_order() -> None:
    blocks = _blocks(_read(docx_rich()))
    body = [(block["kind"], block.get("level"), block["text"]) for block in blocks if "part" not in block][:7]
    assert body == [
        ("heading", 1, "Annual plan"),
        ("heading", 1, "Goals"),
        ("paragraph", None, "Grow steadily."),
        ("list_item", None, "First item"),
        ("list_item", None, "Second item"),
        ("heading", 2, "Details"),
        ("paragraph", None, "See the site"),
    ]


def test_tracked_insertions_are_read_and_deletions_left_out() -> None:
    reply = _read(docx_rich())
    texts = [block["text"] for block in _blocks(reply)]
    assert "Kept added" in texts
    assert not any("removed" in str(text) for text in texts)
    assert any("tracked changes" in note for note in reply["notes"])  # type: ignore[attr-defined]


def test_headers_footers_and_footnotes_follow_the_body_with_their_part() -> None:
    blocks = _blocks(_read(docx_rich()))
    parts = [(block["part"], block["text"]) for block in blocks if "part" in block]
    assert parts == [("header", "Company header"), ("footer", "Page footer"), ("footnote", "A footnote.")]
    first_part = next(index for index, block in enumerate(blocks) if "part" in block)
    assert all("part" in block for block in blocks[first_part:])


def test_a_table_has_rows_and_spans() -> None:
    reply = _read(docx_rich())
    blocks = _blocks(reply)
    rows = [block["text"] for block in blocks if block["kind"] == "table_row"]
    assert rows[:2] == ["Wide", "Left\tRight"]
    table = reply["tables"][0]  # type: ignore[index]
    assert (table["rows"], table["columns"]) == (2, 2)
    wide = next(cell for cell in table["cells"] if cell["text"] == "Wide")
    assert (wide["row"], wide["column"], wide["column_span"]) == (1, 1, 2)
    assert blocks[table["block"] - 1]["text"] == "Wide"


def test_a_nested_table_is_read_after_its_row() -> None:
    reply = _read(docx_rich())
    rows = [block["text"] for block in _blocks(reply) if block["kind"] == "table_row"]
    assert rows == ["Wide", "Left\tRight", "Inner"]
    assert len(reply["tables"]) == 2  # type: ignore[arg-type]


def test_tables_nested_past_max_depth_are_a_limit() -> None:
    _read(docx_nested_tables(3), max_depth=3)
    with pytest.raises(LimitExceeded):
        _read(docx_nested_tables(4), max_depth=3)


def test_a_hyperlink_is_a_link_not_fetched() -> None:
    reply = _read(docx_rich())
    links: list[dict[str, object]] = reply["links"]  # type: ignore[assignment]
    (link,) = links
    assert link["url"] == "https://example.invalid/"
    assert link["text"] == "the site"
    assert _blocks(reply)[int(link["block"]) - 1]["text"] == "See the site"  # type: ignore[call-overload]


def test_comments_are_counted_not_read() -> None:
    reply = _read(docx_rich())
    assert not any("Check this" in str(block["text"]) for block in _blocks(reply))
    assert "The document has 1 comments; they are not read." in reply["notes"]  # type: ignore[operator]


def test_a_docm_is_read_and_its_macros_are_not() -> None:
    texts = [block["text"] for block in _blocks(_read(docm_file()))]
    assert texts == ["Memo", "Body text."]


def test_the_outline_lists_sections_and_counts() -> None:
    outline = docx_outline(docx_rich(), max_items=1000)
    assert outline["sections"] == [
        {"level": 1, "title": "Annual plan"},
        {"level": 1, "title": "Goals"},
        {"level": 2, "title": "Details"},
    ]
    assert (outline["table_count"], outline["comments"], outline["tracked_changes"]) == (2, 1, True)


def test_the_outline_stops_at_the_item_limit() -> None:
    outline = docx_outline(docx_rich(), max_items=2)
    assert len(outline["sections"]) == 2  # type: ignore[arg-type]
    assert outline["listing_truncated"] is True
