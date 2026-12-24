"""The stored form of one image frame's recognized text: written canonically, read back only when it is exactly that."""

from __future__ import annotations

import json
from typing import Any

import pytest

from grenslan.providers import contract as pc
from grenslan.service.ocr_frames import frame_bytes, parse_frame

BLOCKS = (
    pc.OCRBlock(
        "frame two",
        pc.Locator(type="frame", frame=2, region=pc.Region("pixels", 1.0, 2.0, 30.0, 10.0)),
        reading_order=0,
        language="eng",
        confidence=0.9,
        confidence_method="tesseract-word-mean",
    ),
    pc.OCRBlock("no box", pc.Locator(type="frame", frame=2)),
)


def stored(**changes: Any) -> bytes:
    data = json.loads(frame_bytes(2, BLOCKS))
    data.update(changes)
    return json.dumps(data).encode()


def test_a_frame_reads_back_as_written() -> None:
    raw = frame_bytes(2, BLOCKS)
    assert parse_frame(raw, 2) == BLOCKS
    assert frame_bytes(2, BLOCKS) == raw


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        frame_bytes(3, ()),
        json.dumps({"frame": 2, "blocks": [], "extra": 1}).encode(),
    ],
)
def test_anything_but_that_frame_is_refused(raw: bytes) -> None:
    assert parse_frame(raw, 2) is None


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize(
    "block_change",
    [
        {"extra": True},
        {"text": 5},
        {"confidence": 1.5},
        {"locator": {"type": "page", "frame": 2}},
        {"locator": {"type": "frame", "frame": 3}},
        {
            "locator": {
                "type": "frame",
                "frame": 2,
                "region": {"coordinate_space": "points", "x": 0, "y": 0, "width": 1, "height": 1},
            }
        },
    ],
)
def test_a_block_that_is_not_exactly_a_recognized_block_is_refused(block_change: dict[str, Any]) -> None:
    data = json.loads(frame_bytes(2, BLOCKS))
    data["blocks"][0].update(block_change)
    assert parse_frame(json.dumps(data).encode(), 2) is None
