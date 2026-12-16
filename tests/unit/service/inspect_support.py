"""Shared fixtures for ``web_read``, ``web_find`` and ``web_links``: a store, a stand-in worker and the tools."""

from __future__ import annotations

import asyncio
import copy
import secrets
from pathlib import Path
from typing import Any

from artifact_support import APP_A, Harness, _validator, assert_valid, chunks, facts

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction.replies import Block, DocLink, Document, HostFailure
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service.continuations import ContinuationStore
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.representations import Derivations
from grenslan.service.web_inspect import Inspection

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
PAGE = b"<html><body><h1>Flow</h1><p>Water runs downhill.</p></body></html>"
INTRO = "Water runs downhill. Rivers carry it to the sea."
DETAILS = "Evaporation lifts water again; the cycle repeats."
DOCUMENT = Document(
    "html",
    {"title": "Flow"},
    (
        Block("heading", "Intro", level=1),
        Block("paragraph", INTRO),
        Block("heading", "Details", level=1),
        Block("paragraph", DETAILS),
    ),
    (
        DocLink("/rivers", "Rivers", 2),
        DocLink("https://other.test/sea.pdf", "The sea", 4),
    ),
    (),
    (),
    False,
)
GLOBAL_LIMITS: dict[str, Any] = {"max_output_bytes": 1_048_576, "timeout_ms": 30_000}


class Worker:
    """A stand-in for the confined worker: one document, every call recorded."""

    def __init__(self, document: Document | HostFailure = DOCUMENT) -> None:
        self.document = document
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Document | HostFailure:
        self.calls.append({"media_type": media_type, "body": body, **kwargs})
        await asyncio.sleep(0)
        return self.document


def with_native_text(**overrides: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    provider: dict[str, Any] = {"family": "content", "implementation": "native-text", "enabled": True, "limits": {}}
    provider.update(overrides)
    data["providers"]["text"] = provider
    data["routing"]["content"] = ["text"]
    return data


async def providers(**limits: int) -> ProviderSet:
    registry = builtin_registry()
    config = validate_provider_config(with_native_text(limits=limits), registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver)


async def inspection(
    h: Harness, *, limits: dict[str, Any] | None = None, lifetime: float = 900.0, **instance_limits: int
) -> Inspection:
    providing = await providers(**instance_limits)
    return Inspection(
        h.store,
        Derivations(h.store, providing),
        ContinuationStore(lifetime_seconds=lifetime, clock=h.clock),
        providing,
        {**GLOBAL_LIMITS, **(limits or {})},
    )


async def original(h: Harness, data: bytes = PAGE, context: Any = APP_A, media_type: str = "text/html") -> str:
    capture = h.store.open_capture(context, facts())
    published = await h.store.publish(invocation_for(context), capture, chunks([data]), media_type=media_type)
    assert published.artifact is not None
    return str(published.artifact["uri"])


def invocation_for(context: Any = APP_A, tool: str = "web_open", **arguments: Any) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool=tool, arguments=arguments, context=context, principal="p-a"
    )


async def call(handler: Any, tool: str, context: Any = APP_A, **arguments: Any) -> Any:
    """The tool's outcome, its result checked against the public schema; typed loosely for the tests' indexing."""
    assert not handler.semantic_issues(arguments)
    outcome: ToolOutcome = await handler(invocation_for(context, tool, **arguments))
    if outcome.result is not None:
        assert_valid(_validator(f"{tool}_result"), outcome.result)
    return outcome


def codes(outcome: ToolOutcome) -> list[str]:
    return [str(issue.code.value) for issue in outcome.issues]
