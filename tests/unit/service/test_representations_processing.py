"""The public processing record names the model behind generated and model-assisted output (TC-057)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from grenslan.contracts.registry import PACKAGED_REGISTRY
from grenslan.providers import contract as pc
from grenslan.service.representations import public_processing

pytestmark = pytest.mark.gate("A-G06")


def processing_schema() -> Draft202012Validator:
    document: dict[str, Any] = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
    schema = {"$schema": document["$schema"], "$defs": document["$defs"], **document["$defs"]["Processing"]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


def test_generated_processing_names_the_model_and_target_language() -> None:
    settings = (("temperature", 0.0),)
    record = pc.Processing(
        "translation", "generated", "ollama", model="m", target_language="de", material_configuration=settings
    )
    processing = public_processing(record, "ollama-local", 0.0)
    processing_schema().validate(processing)
    assert processing["model"] == "m"
    assert processing["target_language"] == "de"
    assert processing["material_configuration"] == [{"name": "temperature", "value": 0.0}]
    assert "model_assisted" not in processing


def test_model_assisted_ocr_processing_says_so() -> None:
    record = pc.Processing("ocr", "ocr", "model-ocr", model="m", model_version="1", model_assisted=True)
    processing = public_processing(record, "model-ocr-1", 0.0)
    processing_schema().validate(processing)
    assert processing["kind"] == "ocr"
    assert processing["model_assisted"] is True
    assert (processing["model"], processing["model_version"]) == ("m", "1")


def test_deterministic_processing_carries_no_model_fields() -> None:
    processing = public_processing(pc.Processing("native", "deterministic", "pdf"), "pdf-1", 0.0)
    assert set(processing) == {"method", "kind", "provider", "performed_at", "material_configuration"}
