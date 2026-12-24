"""PDF inspection: each page's size and kind, and the outline as sections with page ranges (TC-026)."""

from __future__ import annotations

import pdf_fixtures as pdfs
import pytest

from grenslan.extraction.families import _inspection
from grenslan.extraction.host import handle
from grenslan.extraction.pdf import sections_of
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Inspected, OutlineEntry, PageFact, parse_frame
from grenslan.providers.contract import Locator, Region

pytestmark = [
    pytest.mark.gate("D-G02"),
    pytest.mark.skipif(not pdfs.FONT_FILE.exists(), reason="the DejaVu Sans font is not installed"),
]


def inspected(body: bytes, max_items: int = 1000) -> Inspected:
    header: dict[str, object] = {"operation": "inspect", "media_type": "application/pdf", "max_items": max_items}
    reply, attachments = handle(header, body)
    found = parse_frame(encode_reply(reply, attachments), max_items=max_items)
    assert isinstance(found, Inspected), found
    return found


def test_inspect_reports_each_pages_kind() -> None:
    found = inspected(pdfs.mixed())
    assert [(fact.page, fact.kind) for fact in found.pages_detail] == [(1, "native"), (2, "scanned")]
    assert found.pages_detail[0].width == pytest.approx(595, abs=1)
    assert found.pages_detail[0].text_chars > 20
    nodes = _inspection(found).structure
    assert nodes[1].type == "page"
    assert nodes[1].label == "scanned"
    assert nodes[1].locator == Locator(
        type="page", page=2, region=Region("points", 0, 0, found.pages_detail[1].width, found.pages_detail[1].height)
    )


def test_outline_entries_become_sections_with_page_ranges() -> None:
    found = inspected(pdfs.outline())
    assert found.outline == tuple(OutlineEntry(*entry) for entry in pdfs.OUTLINE)
    assert sections_of(found.outline, 6) == (
        ("1", "Introduction", 1, 3),
        ("2", "Scope", 2, 3),
        ("3", "Methods", 3, 5),
        ("4", "Sampling", 3, 5),
        ("5", "Results", 5, 6),
    )
    sections = [node for node in _inspection(found).structure if node.type == "section"]
    assert [(node.label, node.locator.section, node.locator.page, node.count) for node in sections] == [
        ("Introduction", "1", 1, 3),
        ("Scope", "2", 2, 2),
        ("Methods", "3", 3, 3),
        ("Sampling", "4", 3, 3),
        ("Results", "5", 5, 2),
    ]


def test_a_pdf_without_an_outline_has_no_sections() -> None:
    found = inspected(pdfs.pages(4))
    assert found.outline == ()
    assert sections_of(found.outline, 4) == ()
    assert not [node for node in _inspection(found).structure if node.type == "section"]


def test_page_facts_are_bounded_by_max_items() -> None:
    found = inspected(pdfs.pages(30), max_items=10)
    assert found.counts["pages"] == 30
    assert [fact.page for fact in found.pages_detail] == list(range(1, 11))
    assert found.listing_truncated
    assert not _inspection(found).coverage.complete


def test_page_facts_round_trip_through_the_frame() -> None:
    found = inspected(pdfs.huge_page())
    assert found.pages_detail[1] == PageFact(2, 15000.0, 800.0, "native", 8)


def test_inspection_classifies_the_pages_it_is_asked_for() -> None:
    header = {"operation": "inspect", "media_type": "application/pdf", "max_items": 2, "pages": [150, 9999]}
    reply, attachments = handle(header, pdfs.pages(300))
    found = parse_frame(encode_reply(reply, attachments), max_items=2)
    assert isinstance(found, Inspected)
    assert [fact.page for fact in found.pages_detail] == [150]


def test_inspection_refuses_pages_that_are_not_page_numbers() -> None:
    reply, _ = handle({"operation": "inspect", "media_type": "application/pdf", "pages": ["1"]}, pdfs.pages(3))
    assert reply["status"] == "error"
