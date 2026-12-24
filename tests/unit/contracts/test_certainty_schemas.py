"""Wire schemas for the certainty of text items and matches (TC-051, "Certainty of text")."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[3] / "docs" / "contracts"
REGISTRY: dict[str, Any] = json.loads((CONTRACTS / "TOOL_SCHEMAS.json").read_text(encoding="utf-8"))

PROCESSING = {"method": "pdf", "kind": "ocr"}
CONTENT = {"text": "Total 42", "locator": {"type": "page", "page": 1}, "processing": PROCESSING}
MATCH = {"text": "42", "locator": {"type": "page", "page": 1}}
CERTAINTY = {"uncertain": True, "confidence": 0.91, "confidence_method": "tesseract-word-mean"}


def validator(name: str) -> Draft202012Validator:
    schema = {"$schema": REGISTRY["$schema"], "$defs": REGISTRY["$defs"], **REGISTRY["$defs"][name]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


@pytest.mark.parametrize(("name", "item"), [("Content", CONTENT), ("Match", MATCH)])
def test_content_and_match_accept_certainty(name: str, item: dict[str, Any]) -> None:
    assert list(validator(name).iter_errors({**item, **CERTAINTY})) == []
    assert list(validator(name).iter_errors({**item, "uncertain": True})) == []
    assert list(validator(name).iter_errors(item)) == []


@pytest.mark.parametrize(("name", "item"), [("Content", CONTENT), ("Match", MATCH)])
@pytest.mark.parametrize("certainty", [{"confidence": 0.5}, {"confidence_method": "tesseract-word-mean"}])
def test_confidence_requires_its_method_and_the_reverse(
    name: str, item: dict[str, Any], certainty: dict[str, Any]
) -> None:
    assert list(validator(name).iter_errors({**item, "uncertain": True, **certainty})) != []


@pytest.mark.parametrize(("name", "item"), [("Content", CONTENT), ("Match", MATCH)])
@pytest.mark.parametrize("confidence", [-0.1, 1.1])
def test_confidence_is_between_zero_and_one(name: str, item: dict[str, Any], confidence: float) -> None:
    assert list(validator(name).iter_errors({**item, **CERTAINTY, "confidence": confidence})) != []


@pytest.mark.parametrize("method", ["", "m" * 129])
def test_confidence_method_is_bounded(method: str) -> None:
    assert list(validator("Content").iter_errors({**CONTENT, **CERTAINTY, "confidence_method": method})) != []
