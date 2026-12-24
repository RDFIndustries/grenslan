"""The ``browser_screenshot`` tool through the dispatcher: delivery, refusals and its answers' shape (R-G09).

A text-oriented client gets a reference and no image bytes unless it asks for
them (T-417, T-488); ``inline`` adds the exact PNG within the output limit.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from browser_session_support import (
    PROVIDER,
    SCREENSHOT_PNG,
    WALL,
    FakeBrowser,
    browser_config,
    browser_settings,
    registry,
    validated,
)

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.contracts.registry import ToolRegistry
from grenslan.network.backend import system_resolver
from grenslan.providers.runtime import ProviderSet
from grenslan.service.artifact_tools import ArtifactGetHandler
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactRefused
from grenslan.service.browser_sessions import BrowserSessionStore, browser_limits
from grenslan.service.browser_tools import (
    BrowserNavigateHandler,
    BrowserObserveHandler,
    BrowserScreenshotHandler,
    BrowserSessionCreateHandler,
    screenshot_note,
)
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, ToolDispatcher
from grenslan.service.profiles import profile_tools

pytestmark = pytest.mark.gate("R-G09")

CONTEXT = InvocationContext("app", "user", "agent", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
PRINCIPAL = "principal"
HOST = "grenslan.test:8443"
REGISTRY = ToolRegistry.load()


@dataclass
class Tools:
    fake: FakeBrowser
    dispatcher: ToolDispatcher
    artifacts: Harness
    session_id: str = ""
    page_state: str = ""

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self.dispatcher.invoke(tool, arguments, CONTEXT, principal=PRINCIPAL, host=HOST)
        assert result.envelope is not None
        assert REGISTRY.output_errors(tool, result.envelope) == []
        return result.envelope

    async def shoot(self, **arguments: Any) -> dict[str, Any]:
        return await self.call(
            "browser_screenshot",
            {"browser_session_id": self.session_id, "page_state_id": self.page_state, **arguments},
        )


@pytest.fixture
async def tools(tmp_path: Path) -> AsyncIterator[Tools]:
    fake = FakeBrowser()
    config = validated(browser_config({PROVIDER: browser_settings()}), fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    artifacts = make_harness(tmp_path, retain_after_delivery=1.0)
    store = BrowserSessionStore(providers, browser_limits(config), artifacts=artifacts.store, wall=lambda: WALL)
    limits = {**config.data["limits"], "max_output_bytes": 4096}
    dispatcher = ToolDispatcher(
        REGISTRY,
        handlers={
            "browser_session_create": BrowserSessionCreateHandler(store, providers, config),
            "browser_navigate": BrowserNavigateHandler(store, config),
            "browser_observe": BrowserObserveHandler(store, limits),
            "browser_screenshot": BrowserScreenshotHandler(store, artifacts.store, limits),
            "artifact_get": ArtifactGetHandler(artifacts.store, limits),
        },
        policy=type("Allow", (), {"permits": lambda self, context, tool: True})(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=100, max_depth=16),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=5.0,
    )
    t = Tools(fake, dispatcher, artifacts)
    created = await t.call("browser_session_create", {})
    t.session_id = created["result"]["session"]["browser_session_id"]
    navigated = await t.call(
        "browser_navigate", {"browser_session_id": t.session_id, "url": "https://example.test/start"}
    )
    t.page_state = navigated["result"]["page"]["page_state_id"]
    try:
        yield t
    finally:
        await store.shutdown()
        await artifacts.store.shutdown(drain_seconds=0)
        await providers.shutdown()


def codes(envelope: dict[str, Any]) -> list[str]:
    return [issue["code"] for issue in envelope["issues"]]


async def test_reference_is_the_default_and_carries_no_image_bytes(tools: Tools) -> None:
    envelope = await tools.shoot()
    assert envelope["status"] == "completed", envelope["issues"]
    result = envelope["result"]
    assert set(result) == {"page", "artifact"}
    assert result["artifact"]["media_type"] == "image/png"
    assert result["artifact"]["sha256"] == hashlib.sha256(SCREENSHOT_PNG).hexdigest()
    assert result["page"]["page_state_id"] == tools.page_state
    assert result["page"]["capture"]["capture_id"] == result["artifact"]["capture_id"]


async def test_download_answers_the_reference(tools: Tools) -> None:
    envelope = await tools.shoot(delivery="download")
    assert envelope["status"] == "completed"
    assert set(envelope["result"]) == {"page", "artifact"}


async def test_inline_adds_the_png_as_base64(tools: Tools) -> None:
    envelope = await tools.shoot(delivery="inline")
    assert envelope["status"] == "completed", envelope["issues"]
    inline = envelope["result"]["inline"]
    assert base64.b64decode(inline["inline_base64"]) == SCREENSHOT_PNG
    assert inline["media_type"] == "image/png"
    assert inline["locator"] == {"type": "whole"}
    assert inline["processing"] == {"method": "original_bytes", "kind": "deterministic"}


async def test_inline_over_the_output_limit_is_partial_with_the_reference_only(tools: Tools) -> None:
    tools.fake.screenshot_image = SCREENSHOT_PNG + b"\x00" * 6000
    envelope = await tools.shoot(delivery="inline")
    assert envelope["status"] == "partial"
    assert set(envelope["result"]) == {"page", "artifact"}
    assert [(issue["code"], issue["message"]) for issue in envelope["issues"]] == [
        (
            "resource_limit",
            "the screenshot is larger than the inline output limit; fetch its artifact with artifact_get",
        )
    ]


async def test_an_inline_answer_does_not_shorten_the_artifacts_life(tools: Tools) -> None:
    envelope = await tools.shoot(delivery="inline")
    artifact = envelope["result"]["artifact"]
    again = await tools.call("artifact_get", {"artifact_uri": artifact["uri"]})
    assert again["result"]["artifact"]["expires_at"] == artifact["expires_at"]


async def test_a_region_of_an_earlier_artifact_is_unsupported_and_the_browser_is_not_called(tools: Tools) -> None:
    region = {
        "coordinate_space": "points",
        "x": 0,
        "y": 0,
        "width": 10,
        "height": 10,
        "reference_artifact_uri": "grenslan://artifacts/art_earlier",
    }
    envelope = await tools.shoot(target="region", region=region)
    assert (envelope["status"], codes(envelope)) == ("failed", ["unsupported_capability"])
    assert tools.fake.screenshots == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"target": "viewport", "region": {"coordinate_space": "points", "x": 0, "y": 0, "width": 1, "height": 1}},
        {"target": "full_page", "element_id": "el_1"},
        {"region": {"coordinate_space": "points", "x": 0, "y": 0, "width": 1, "height": 1}},
    ],
)
async def test_a_region_or_element_id_with_another_target_is_invalid(tools: Tools, arguments: dict[str, Any]) -> None:
    envelope = await tools.shoot(**arguments)
    assert (envelope["status"], codes(envelope)) == ("failed", ["invalid_request"])
    assert tools.fake.screenshots == []


async def test_a_result_over_the_output_limit_fails_and_releases_the_artifact(tools: Tools) -> None:
    envelope = await tools.shoot(execution={"max_output_bytes": 200})
    assert (envelope["status"], codes(envelope)) == ("failed", ["resource_limit"])
    assert tools.artifacts.store._live == {}
    assert tools.artifacts.budget.used == 0


async def test_an_element_screenshot_reaches_the_provider_with_its_handle(tools: Tools) -> None:
    observed = await tools.call("browser_observe", {"browser_session_id": tools.session_id, "include": ["elements"]})
    tools.page_state = observed["result"]["page"]["page_state_id"]
    element_id = observed["result"]["elements"][0]["element_id"]
    envelope = await tools.shoot(target="element", element_id=element_id)
    assert envelope["status"] == "completed", envelope["issues"]
    ((request, _),) = tools.fake.screenshots
    assert request.target == "element"
    assert request.element is not None


def test_the_screenshot_note_states_its_coordinates_and_delivery() -> None:
    note = screenshot_note()
    assert "without scrolling" in note
    assert "points are CSS pixels of the page" in note
    assert "inline only within the output limit" in note


async def test_an_artifact_refused_before_its_inline_read_is_reported_as_the_store_reports_it(
    tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = Issue(IssueCode.NOT_FOUND, "no artifact with this ID is available to this context", retryable=False)

    def refused(context: InvocationContext, artifact_id: str) -> Any:
        raise ArtifactRefused(gone)

    monkeypatch.setattr(tools.artifacts.store, "deliver", refused)
    envelope = await tools.shoot(delivery="inline")
    assert envelope["status"] == "partial"
    assert set(envelope["result"]) == {"page", "artifact"}
    assert [(issue["code"], issue["message"]) for issue in envelope["issues"]] == [("not_found", gone.message)]
