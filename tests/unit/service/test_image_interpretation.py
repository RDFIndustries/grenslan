"""``image_inspect`` with ``interpretation``: the image's facts, then a model's reading of each frame (TC-033)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import image_fixtures as fx
import pytest
from artifact_support import APP_A, Harness, make_harness
from document_support import call, core, provider_data, started
from image_support import LIMIT, detect, image_original
from in_process_worker import in_process

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families, ocr_provider
from grenslan.providers.builtin import builtin_registry
from grenslan.service import recheck
from grenslan.service.image_tools import ImageInspectHandler
from grenslan.service.intelligence import Interpreter
from grenslan.service.profiles import profile_tools
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

from intelligence_fixtures import add_intelligence, disclosure
from model_fixtures import ModelServer, Reply, model_server

pytestmark = pytest.mark.gate("A-G06", "A-G08")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def server() -> Iterator[ModelServer]:
    with model_server("ollama") as running:
        yield running


async def inspector(h: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer, **kw: Any) -> ImageInspectHandler:
    monkeypatch.setattr(families, "run_extraction", in_process)
    monkeypatch.setattr(ocr_provider, "run_extraction", in_process)
    monkeypatch.setattr(recheck, "run_extraction", in_process)
    data = provider_data(pdf=False, max_input_bytes=LIMIT, max_output_bytes=LIMIT, max_memory_bytes=1 << 30)
    data["providers"]["image"] = {"family": "content", "implementation": "image", "enabled": True, "limits": {}}
    data["routing"]["content"] = [*data["routing"]["content"], "image"]
    add_intelligence(data, {"model-a": (server, "ollama")}, **kw)
    providing = await started(data)
    config = validate_provider_config(data, builtin_registry().specs())
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(max_bytes=LIMIT), detect=detect)
    interpreter = Interpreter(providing, config, profile=profile_tools("full"))
    return ImageInspectHandler(core(h, providing, derivations), derivations, uploads, interpreter=interpreter)


def holder() -> Any:
    import dataclasses

    return dataclasses.replace(APP_A, permissions=APP_A.permissions | {"image_inspect", "intelligence"})


def readings(outcome: Any) -> list[dict[str, Any]]:
    return [item for item in outcome.result.get("content", []) if item["processing"]["kind"] == "generated"]


async def test_a_summary_follows_the_image_facts(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await inspector(harness, monkeypatch, server)
    server.script(Reply.text("A small red square."))
    uri = await image_original(harness, fx.png("RGB"), "image/png")
    outcome = await call(handler, "image_inspect", holder(), artifact_uri=uri,
                         interpretation={"capability": "summarization"})  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    assert outcome.result["image"]["width"] == 16
    (reading,) = readings(outcome)
    assert reading["text"] == "A small red square."
    assert reading["locator"] == {"type": "whole"}
    assert reading["processing"]["method"] == "summarization"
    assert reading["artifact"]["representation"] == "text"
    (body,) = server.chat_bodies()
    assert len(body["messages"][1]["images"]) == 1


async def test_a_scope_without_images_returns_the_facts_alone(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await inspector(harness, monkeypatch, server, scopes={"model-a": disclosure(allow_images=False)})
    uri = await image_original(harness, fx.png("RGB"), "image/png")
    outcome = await call(handler, "image_inspect", holder(), artifact_uri=uri,
                         interpretation={"capability": "vision"})  # fmt: skip
    assert outcome.status.value == "partial"
    assert [issue.code.value for issue in outcome.issues] == ["access_restricted"]
    assert outcome.result["image"]["width"] == 16
    assert readings(outcome) == []
    assert server.chats == []


async def test_each_frame_of_an_animation_is_read(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await inspector(harness, monkeypatch, server)
    uri = await image_original(harness, fx.animated("GIF"), "image/gif")
    outcome = await call(handler, "image_inspect", holder(), artifact_uri=uri,
                         interpretation={"capability": "vision"})  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    assert [item["locator"] for item in readings(outcome)] == [
        {"type": "frame", "frame": 1}, {"type": "frame", "frame": 2}, {"type": "frame", "frame": 3}
    ]  # fmt: skip
    assert len(server.chats) == 3


async def test_without_the_permission_nothing_is_sent(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    handler = await inspector(harness, monkeypatch, server)
    uri = await image_original(harness, fx.png("RGB"), "image/png")
    outcome = await call(handler, "image_inspect", artifact_uri=uri, interpretation={"capability": "vision"})
    assert [issue.code.value for issue in outcome.issues] == ["access_restricted"]
    assert server.chats == []
