"""PPTX reading in the parser worker: each slide's title, objects in shape order and notes, hidden slides marked."""

from __future__ import annotations

import pytest
from binary_fixtures import pptm_file, pptx_nested_groups, pptx_rich

from grenslan.extraction.document import DocumentBuilder, LimitExceeded
from grenslan.extraction.office_pptx import pptx_facts, read_pptx


def _read(body: bytes, max_depth: int = 16) -> dict[str, object]:
    builder = DocumentBuilder("pptx", output_bytes=1 << 20, max_items=1000)
    read_pptx(body, builder, max_depth)
    return builder.reply()


def _blocks(reply: dict[str, object]) -> list[dict[str, object]]:
    return reply["blocks"]  # type: ignore[return-value]


@pytest.mark.gate("D-G04")
def test_slide_title_then_objects_in_shape_order() -> None:
    first = [(block["kind"], block["text"]) for block in _blocks(_read(pptx_rich())) if block["slide"] == 1]
    assert first == [
        ("heading", "Plan"),
        ("paragraph", "First point"),
        ("paragraph", "Second point"),
        ("table_row", "Wide"),
        ("table_row", "Left\tRight"),
        ("paragraph", "Grouped"),
        ("paragraph", "Speak slowly"),
    ]


def test_objects_are_named_by_shape_name_and_id() -> None:
    blocks = _blocks(_read(pptx_rich()))
    body = next(block for block in blocks if block["text"] == "First point")
    assert str(body["object"]).startswith("Body #")
    assert str(body["object"]).removeprefix("Body #").isdigit()


def test_a_table_has_its_spans() -> None:
    reply = _read(pptx_rich())
    tables: list[dict[str, object]] = reply["tables"]  # type: ignore[assignment]
    (table,) = tables
    cells: list[dict[str, object]] = table["cells"]  # type: ignore[assignment]
    wide = next(cell for cell in cells if cell["text"] == "Wide")
    assert (wide["row"], wide["column"], wide["column_span"]) == (1, 1, 2)
    assert (table["rows"], table["columns"]) == (2, 2)


def test_group_contents_are_read() -> None:
    assert any(block["text"] == "Grouped" for block in _blocks(_read(pptx_rich())))


def test_groups_nested_past_max_depth_are_a_limit() -> None:
    assert [block["text"] for block in _blocks(_read(pptx_nested_groups(3), max_depth=3))] == ["Deep"]
    with pytest.raises(LimitExceeded):
        _read(pptx_nested_groups(4), max_depth=3)


def test_notes_follow_their_slide() -> None:
    notes = [block for block in _blocks(_read(pptx_rich())) if block.get("object") == "notes"]
    assert [(block["slide"], block["text"]) for block in notes] == [(1, "Speak slowly")]


def test_hidden_slides_are_read_and_marked_hidden() -> None:
    blocks = _blocks(_read(pptx_rich()))
    secret = next(block for block in blocks if block["text"] == "Secret")
    assert (secret["slide"], secret["hidden"]) == (2, True)
    assert not any(block.get("hidden") for block in blocks if block["slide"] == 1)


def test_charts_are_counted_not_read() -> None:
    assert "The presentation has 1 charts or diagrams; they are not read." in _read(pptx_rich())["notes"]  # type: ignore[operator]


def test_pptx_facts_list_slides_with_titles_and_hidden_state() -> None:
    facts = pptx_facts(pptx_rich(), max_items=100)
    assert facts["slides"] == [
        {"number": 1, "title": "Plan", "hidden": False},
        {"number": 2, "title": "Secret", "hidden": True},
    ]
    assert (facts["charts"], facts["media"], facts["notes"]) == (1, 1, 1)


def test_the_slide_listing_stops_at_the_item_limit() -> None:
    facts = pptx_facts(pptx_rich(), max_items=1)
    assert len(facts["slides"]) == 1  # type: ignore[arg-type]
    assert facts["listing_truncated"] is True


def test_a_pptm_is_read_and_its_macros_are_not() -> None:
    assert [block["text"] for block in _blocks(_read(pptm_file()))] == ["Slide 1", "Slide 2"]


def test_a_shape_without_geometry_is_read_with_its_neighbors() -> None:
    import io

    import pptx
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(1), Inches(2), Inches(1))
    shape.text_frame.text = "No geometry"
    geometry = shape._element.spPr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}prstGeom")
    shape._element.spPr.remove(geometry)
    after = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(2), Inches(1))
    after.text_frame.text = "After"
    buffer = io.BytesIO()
    presentation.save(buffer)
    texts = [block["text"] for block in _blocks(_read(buffer.getvalue()))]
    assert "No geometry" in texts
    assert "After" in texts
