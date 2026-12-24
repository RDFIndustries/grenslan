"""The stored form of the text an OCR processor recognized in one frame of an image (TC-033, AD-437).

``image_ocr`` keeps each frame it recognized completely as a ``structured`` derived artifact of the image's
original, so its owner can have the frame again without recognizing it again. The form is canonical JSON:
``{"frame": n, "blocks": [...]}``, each block with exactly its text, frame locator, reading order, language,
confidence and confidence method. Reading one back is a closed check: anything but exactly that form for that
frame is refused, and the caller treats a refusal as an integrity failure of the stored bytes, never as a
reason to recognize again.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any

from grenslan.providers import contract as pc

OCR_FRAME_MEDIA_TYPE = "application/json"

_BLOCK_FIELDS = frozenset({"text", "locator", "reading_order", "language", "confidence", "confidence_method"})
_REGION_FIELDS = ("x", "y", "width", "height")


def _locator(locator: pc.Locator) -> dict[str, Any]:
    wire: dict[str, Any] = {"type": locator.type, "frame": locator.frame}
    if locator.region is not None:
        region = locator.region
        wire["region"] = {
            "coordinate_space": region.coordinate_space,
            **{name: getattr(region, name) for name in _REGION_FIELDS},
        }
    return wire


def frame_bytes(frame: int, blocks: Sequence[pc.OCRBlock]) -> bytes:
    """The canonical stored form of ``blocks``, the text recognized in ``frame``."""
    data = {
        "frame": frame,
        "blocks": [
            {
                "text": block.text,
                "locator": _locator(block.locator),
                "reading_order": block.reading_order,
                "language": block.language,
                "confidence": block.confidence,
                "confidence_method": block.confidence_method,
            }
            for block in blocks
        ],
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _parsed_locator(value: object, frame: int) -> pc.Locator | None:
    if not isinstance(value, dict) or value.get("type") != "frame" or value.get("frame") != frame:
        return None
    if set(value) - {"type", "frame", "region"}:
        return None
    region = value.get("region")
    if region is None:
        return pc.Locator(type="frame", frame=frame)
    if not isinstance(region, dict) or set(region) != {"coordinate_space", *_REGION_FIELDS}:
        return None
    if region["coordinate_space"] != "pixels":
        return None
    numbers = [_number(region[name]) for name in _REGION_FIELDS]
    if any(number is None for number in numbers):
        return None
    x, y, width, height = (float(number) for number in numbers if number is not None)
    return pc.Locator(type="frame", frame=frame, region=pc.Region("pixels", x, y, width, height))


def _parsed_block(value: object, frame: int) -> pc.OCRBlock | None:
    if not isinstance(value, dict) or set(value) != _BLOCK_FIELDS:
        return None
    text, order, language, confidence, method = (
        value["text"],
        value["reading_order"],
        value["language"],
        value["confidence"],
        value["confidence_method"],
    )
    if not isinstance(text, str):
        return None
    if order is not None and (isinstance(order, bool) or not isinstance(order, int) or order < 0):
        return None
    if language is not None and not isinstance(language, str):
        return None
    if method is not None and not isinstance(method, str):
        return None
    if confidence is not None:
        number = _number(confidence)
        if number is None or not 0 <= number <= 1:
            return None
        confidence = number
    locator = _parsed_locator(value["locator"], frame)
    if locator is None:
        return None
    return pc.OCRBlock(text, locator, order, language, confidence, method)


def parse_frame(raw: bytes, frame: int) -> tuple[pc.OCRBlock, ...] | None:
    """The blocks ``raw`` stores for ``frame``; None unless it is exactly the stored form of that frame."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"frame", "blocks"} or data["frame"] != frame:
        return None
    if not isinstance(data["blocks"], list):
        return None
    blocks: list[pc.OCRBlock] = []
    for value in data["blocks"]:
        block = _parsed_block(value, frame)
        if block is None:
            return None
        blocks.append(block)
    return tuple(blocks)
