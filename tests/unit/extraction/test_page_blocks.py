"""Page-aware blocks in a worker's reply: pages, regions and certainty (protocol v6; TC-051)."""

from __future__ import annotations

import json

import pytest

from grenslan.extraction.document import DocumentBuilder
from grenslan.extraction.protocol import MAX_PAGE_POINTS, PROTOCOL_VERSION, ProtocolViolation
from grenslan.extraction.replies import Block, Document, document_bytes, parse_reply
from grenslan.extraction.representation import Representation
from grenslan.providers.contract import Locator, Range, Region

pytestmark = pytest.mark.gate("E-G08")


def reply(*blocks: dict[str, object], **overrides: object) -> bytes:
    value: dict[str, object] = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": "pdf",
        "metadata": {},
        "blocks": list(blocks),
        "links": [],
        "nodes": [],
        "columns": [],
        "tables": [],
        "truncated": False,
        "listing_truncated": False,
        "page": 3,
    }
    value.update(overrides)
    return json.dumps(value).encode()


NATIVE = {"kind": "paragraph", "text": "Load 5 kN", "page": 3, "region": [72.0, 90.5, 200.0, 14.0]}
OCR = {
    "kind": "paragraph",
    "text": "Total 42",
    "page": 3,
    "region": [72.0, 120.0, 80.0, 12.0],
    "source": "ocr",
    "uncertain": True,
    "confidence": 0.91,
}


def test_a_page_block_round_trips() -> None:
    document = parse_reply(reply(NATIVE, OCR), max_items=10)
    assert isinstance(document, Document)
    assert document.page == 3
    assert document.blocks == (
        Block("paragraph", "Load 5 kN", page=3, region=(72.0, 90.5, 200.0, 14.0)),
        Block(
            "paragraph",
            "Total 42",
            page=3,
            region=(72.0, 120.0, 80.0, 12.0),
            source="ocr",
            confidence=0.91,
            uncertain=True,
        ),
    )
    assert parse_reply(document_bytes(document), max_items=10) == document


def test_the_builder_writes_page_blocks() -> None:
    builder = DocumentBuilder("pdf", output_bytes=1 << 16, max_items=10, page=3)
    builder.add("paragraph", "Load 5 kN", page=3, region=(72.0, 90.5, 200.0, 14.0))
    builder.add("paragraph", "Total 42", page=3, region=(72.0, 120.0, 80.0, 12.0), source="ocr", confidence=0.91)
    document = parse_reply(json.dumps(builder.reply()).encode(), max_items=10)
    assert isinstance(document, Document)
    assert document.blocks[1].uncertain
    assert document.blocks[1].source == "ocr"


@pytest.mark.parametrize(
    "block",
    [
        {**OCR, "uncertain": False},
        {key: value for key, value in OCR.items() if key != "uncertain"},
        {**NATIVE, "confidence": 1.5},
    ],
)
def test_ocr_text_must_be_uncertain(block: dict[str, object]) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(block), max_items=10)


def test_ocr_text_read_by_a_model_has_no_confidence() -> None:
    unscored = {key: value for key, value in OCR.items() if key != "confidence"}
    document = parse_reply(reply(unscored), max_items=10)
    assert isinstance(document, Document)
    assert document.blocks[0].uncertain
    assert document.blocks[0].confidence is None


@pytest.mark.parametrize(
    "region",
    [[0, 0, MAX_PAGE_POINTS + 1, 10], [-1, 0, 10, 10], [MAX_PAGE_POINTS + 1, 0, 1, 1], [0, 0, 1], [0, 0, 1, 1, 1]],
)
def test_a_region_beyond_the_page_bound_is_refused(region: list[float]) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply({**NATIVE, "region": region}), max_items=10)


@pytest.mark.parametrize("overrides", [{"page": 0}, {"blocks": [{**NATIVE, "page": 0}]}])
def test_a_page_below_one_is_refused(overrides: dict[str, object]) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(NATIVE, **overrides), max_items=10)


def test_page_locators_carry_page_and_region() -> None:
    document = parse_reply(reply(NATIVE, OCR), max_items=10)
    assert isinstance(document, Document)
    representation = Representation.of(document)
    assert representation.locator(1) == Locator(
        type="page",
        page=3,
        region=Region("points", 72.0, 120.0, 80.0, 12.0),
        paragraph=2,
        character_range=Range(11, 19),
    )
    assert representation.certainty(0) == (False, None, None)
    assert representation.certainty(1) == (True, 0.91, "tesseract-word-mean")


def test_v5_replies_are_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(NATIVE, protocol=5), max_items=10)
