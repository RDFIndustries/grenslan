"""``capabilities_get`` for optional intelligence: interpretation and model-assisted OCR, by tool (TC-057, TC-062).

Each is ``enabled`` when the caller holds ``intelligence`` and a serving instance declares what it needs,
``unavailable`` when one declares it and none serves, and otherwise ``disabled``. An enabled entry lists the
capabilities its instances serve.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from artifact_support import APP_A
from document_support import call, provider_data, started

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.intelligence import model_ocr
from grenslan.providers.builtin import builtin_registry
from grenslan.server.runner import generated_notes
from grenslan.service.capabilities import CapabilitiesHandler, public_limits
from grenslan.service.intelligence import Interpreter
from grenslan.service.profiles import profile_tools

from intelligence_fixtures import add_intelligence
from model_fixtures import ModelServer, model_server

pytestmark = pytest.mark.gate("A-G06")

TOOLS = ("document_read", "image_inspect", "image_ocr")
ENTRIES = (
    "document_read.interpretation",
    "image_inspect.interpretation",
    "document_read.model_assisted_ocr",
    "image_ocr.model_assisted",
)


@pytest.fixture
def server() -> Iterator[ModelServer]:
    with model_server("ollama") as running:
        yield running


async def confined(*args: object) -> None:
    return None


async def report(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    *,
    permissions: frozenset[str] = frozenset({"intelligence"}),
    ocr: bool = False,
    **kw: Any,
) -> dict[str, dict[str, Any]]:
    monkeypatch.setattr(model_ocr, "confinement_problem", confined)
    data = add_intelligence(provider_data(pdf=True), {"model-a": (server, "ollama")}, **kw)
    if ocr:
        data["providers"]["model-ocr-1"] = {
            "family": "ocr",
            "implementation": "model-ocr",
            "enabled": True,
            "limits": {},
            "ocr": {"model_assisted": True, "intelligence_provider": "model-a"},
        }
        data["routing"]["ocr"] = ["model-ocr-1"]
    providing = await started(data)
    config = validate_provider_config(data, builtin_registry().specs())
    profile = profile_tools("full")
    handler = CapabilitiesHandler(
        registry=ToolRegistry.load(),
        providers=providing,
        requirements={"capabilities_get": (), **dict.fromkeys(TOOLS, ())},
        profile_name="full",
        profile=profile,
        limits=public_limits(config),
        interpreter=Interpreter(providing, config, profile=profile),
    )
    caller = dataclasses.replace(APP_A, permissions=frozenset({"capabilities_get", *TOOLS}) | permissions)
    outcome = await call(handler, "capabilities_get", caller)
    return {entry["name"]: entry for entry in outcome.result["capabilities"]}


async def test_an_instance_serving_summarization_enables_interpretation(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    entries = await report(monkeypatch, server, capabilities={"model-a": ["summarization"]})
    for name in ("document_read.interpretation", "image_inspect.interpretation"):
        assert entries[name]["status"] == "enabled"
        assert entries[name]["providers"] == ["model-a"]
        assert "serves summarization" in entries[name]["limitations"]
    assert entries["image_ocr.model_assisted"]["status"] == "disabled"


async def test_an_instance_not_answering_leaves_interpretation_unavailable(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.healthy = False
    entries = await report(monkeypatch, server)
    assert entries["document_read.interpretation"] == {"name": "document_read.interpretation", "status": "unavailable"}


async def test_intelligence_switched_off_is_disabled(monkeypatch: pytest.MonkeyPatch, server: ModelServer) -> None:
    entries = await report(monkeypatch, server, enabled=False)
    assert {name: entries[name]["status"] for name in ENTRIES} == dict.fromkeys(ENTRIES, "disabled")


async def test_a_caller_without_the_permission_is_disabled(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    entries = await report(monkeypatch, server, permissions=frozenset())
    assert {name: entries[name]["status"] for name in ENTRIES} == dict.fromkeys(ENTRIES, "disabled")
    assert entries["intelligence"]["status"] == "disabled"


async def test_a_model_ocr_instance_enables_model_assisted_ocr(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    entries = await report(monkeypatch, server, ocr=True)
    for name in ("document_read.model_assisted_ocr", "image_ocr.model_assisted"):
        assert entries[name]["status"] == "enabled"
        assert entries[name]["providers"] == ["model-ocr-1"]
        assert "serves model_ocr" in entries[name]["limitations"]


async def test_model_assisted_ocr_through_a_model_not_answering_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.healthy = False
    entries = await report(monkeypatch, server, ocr=True)
    assert entries["image_ocr.model_assisted"]["status"] == "unavailable"


def test_the_tools_that_may_send_to_a_model_say_what_generated_output_is() -> None:
    expected = (
        "Generated output is a model's reading of the source, attributed to its provider and model; "
        "it is not source content."
    )
    notes = generated_notes(SimpleNamespace(enabled=True))
    assert set(notes) == set(TOOLS)
    for tool in TOOLS:
        assert notes[tool]() == expected


def test_without_intelligence_no_tool_speaks_of_generated_output() -> None:
    for interpreter in (None, SimpleNamespace(enabled=False)):
        notes = generated_notes(interpreter)
        assert all(note() == "" for note in notes.values())
