"""A selection is divided into units by locator, each small enough to send whole (TC-057, PC-049)."""

from __future__ import annotations

import pytest

from grenslan.extraction.replies import Block, Document
from grenslan.extraction.representation import Representation
from grenslan.service.interpretation_units import text_units

pytestmark = pytest.mark.gate("A-G06")


def representation(*blocks: Block, format: str = "pdf") -> Representation:
    return Representation(Document(format, {}, tuple(blocks), (), (), (), False))


def paragraph(text: str, page: int | None = None, **kw: object) -> Block:
    return Block("paragraph", text, page=page, **kw)  # type: ignore[arg-type]


def everything(found: Representation) -> object:
    return found.select(None)


def test_units_never_cross_a_page() -> None:
    found = representation(paragraph("One.", 1), paragraph("Two.", 1), paragraph("Three.", 1), paragraph("Four.", 2))
    units, uncovered = text_units(found, found.select(None), 10_000)
    assert [unit.locator for unit in units] == [{"type": "page", "page": 1}, {"type": "page", "page": 2}]
    assert [unit.text for unit in units] == ["One.\n\nTwo.\n\nThree.", "Four."]
    assert [unit.blocks for unit in units] == [(0, 1, 2), (3,)]
    assert uncovered == []


def test_a_page_over_the_limit_is_split_between_paragraphs() -> None:
    first, second, third = "a" * 30, "b" * 30, "c" * 30
    found = representation(paragraph(first, 1), paragraph(second, 1), paragraph(third, 1))
    units, uncovered = text_units(found, found.select(None), 70)
    assert [unit.text for unit in units] == [f"{first}\n\n{second}", third]
    assert units[0].locator == {"type": "page", "page": 1, "character_range": {"start": 0, "end": 62}}
    assert units[1].locator == {"type": "page", "page": 1, "character_range": {"start": 64, "end": 94}}
    assert uncovered == []


def test_a_paragraph_over_the_limit_is_its_own_unit_marked_not_to_send() -> None:
    found = representation(paragraph("x" * 5000, 1), paragraph("Short.", 1))
    units, uncovered = text_units(found, found.select(None), 4000)
    assert [unit.text for unit in units] == ["x" * 5000, "Short."]
    assert units[0].oversized is not None
    assert "4000" in units[0].oversized
    assert units[1].oversized is None
    assert units[0].locator["character_range"] == {"start": 0, "end": 5000}
    assert uncovered == []


def test_a_page_without_text_is_uncovered() -> None:
    found = representation(format="pdf")
    units, uncovered = text_units(found, found.select(None), 4000, page=3)
    assert units == []
    assert [(item.locator, item.reason) for item in uncovered] == [
        ({"type": "page", "page": 3}, "there is no text to interpret on this page")
    ]


def test_paragraphs_of_an_unpaged_document_are_packed_in_runs() -> None:
    found = representation(paragraph("Alpha."), paragraph("Beta."), paragraph("Gamma."), format="docx")
    units, _ = text_units(found, found.select(None), 14)
    assert [unit.text for unit in units] == ["Alpha.\n\nBeta.", "Gamma."]
    assert [unit.locator for unit in units] == [
        {"type": "offset", "character_range": {"start": 0, "end": 13}},
        {"type": "offset", "character_range": {"start": 15, "end": 21}},
    ]


def test_slides_and_sheets_are_units_of_their_own() -> None:
    found = representation(
        Block("paragraph", "Title one", slide=1),
        Block("paragraph", "Title two", slide=2),
        format="pptx",
    )
    units, _ = text_units(found, found.select(None), 1000)
    assert [unit.locator for unit in units] == [{"type": "slide", "slide": 1}, {"type": "slide", "slide": 2}]
    sheet = representation(
        Block("cell", "1", sheet="Data", cell="A1"), Block("cell", "2", sheet="Other", cell="A1"), format="xlsx"
    )
    units, _ = text_units(sheet, sheet.select(None), 1000)
    assert [unit.locator for unit in units] == [{"type": "sheet", "sheet": "Data"}, {"type": "sheet", "sheet": "Other"}]


def test_a_unit_is_measured_in_bytes() -> None:
    found = representation(paragraph("é" * 10), paragraph("é" * 10), format="docx")
    units, _ = text_units(found, found.select(None), 30)
    assert len(units) == 2
