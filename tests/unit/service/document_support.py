"""Shared fixtures for the ``document_*`` tools: native text and PDF processors, and a stand-in detector."""

from __future__ import annotations

import copy
import secrets
from typing import Any

from artifact_support import APP_A, WALL, Harness, _validator, assert_valid, chunks
from inspect_support import GLOBAL_LIMITS, SAMPLE

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction.replies import Detected, HostFailure, Inspected
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service.artifacts import Staged
from grenslan.service.continuations import ContinuationStore
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.documents import Inspection
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

PDF_INSPECTED = Inspected(
    format="pdf",
    metadata={"title": "Annual report", "author": "A. Writer", "language": "en"},
    counts={"pages": 12},
    image=None,
    encrypted=False,
)


class Detector:
    """A stand-in for the confined detection worker: one format for everything, every call recorded."""

    def __init__(self, answer: Detected | HostFailure | Exception | None = None) -> None:
        self.answer = answer or Detected("html")
        self.calls: list[tuple[bytes, str]] = []

    async def __call__(self, data: bytes, media_type: str, **kwargs: Any) -> Detected | HostFailure:
        self.calls.append((data, media_type))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class PdfWorker:
    """A stand-in for the confined worker as the PDF processor runs it."""

    def __init__(self, inspected: Inspected = PDF_INSPECTED) -> None:
        self.inspected = inspected
        self.calls = 0

    async def __call__(self, *args: Any, **kwargs: Any) -> Inspected:
        self.calls += 1
        return self.inspected


def provider_data(*, pdf: bool, **limits: int) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    text = {"family": "content", "implementation": "native-text", "enabled": True, "limits": limits}
    data["providers"]["text"] = text
    for name, value in limits.items():
        data["limits"][name] = max(int(data["limits"].get(name, 0)), value)
    routing = ["text"]
    if pdf:
        data["providers"]["pdf"] = {"family": "content", "implementation": "pdf", "enabled": True, "limits": {}}
        routing.append("pdf")
    data["routing"]["content"] = routing
    return data


async def providers(*, pdf: bool = False, **limits: int) -> ProviderSet:
    """Native text, with ``limits`` on its instance, and with ``pdf`` the PDF processor after it."""
    return await started(provider_data(pdf=pdf, **limits))


async def started(data: dict[str, Any]) -> ProviderSet:
    """The provider set ``data`` configures."""
    registry = builtin_registry()
    config = validate_provider_config(data, registry.specs())
    return await ProviderSet.start(config, registry, resolver=system_resolver)


def core(h: Harness, providing: ProviderSet, derivations: Derivations) -> Inspection:
    return Inspection(
        h.store,
        derivations,
        ContinuationStore(lifetime_seconds=900.0, clock=h.clock),
        providing,
        GLOBAL_LIMITS,
    )


def uploads(h: Harness, detector: Detector) -> Uploads:
    return Uploads(h.store, UploadSettings(), detect=detector, wall=lambda: WALL)


async def upload(
    h: Harness, data: bytes, *, label: str | None = None, context: Any = APP_A, media_type: str = "text/plain"
) -> str:
    """An uploaded original's URI, published as an upload would publish it."""
    invocation = invocation_for(context, "artifact_get")
    staged = await h.store.stage(invocation, chunks([data]), max_bytes=1 << 26)
    assert isinstance(staged, Staged), staged
    capture = h.store.open_supplied_capture(context, label=label, captured_at=WALL)
    published = await staged.commit(capture, media_type=media_type)
    assert published.artifact is not None
    return str(published.artifact["uri"])


def invocation_for(context: Any = APP_A, tool: str = "document_open", **arguments: Any) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool=tool, arguments=arguments, context=context, principal="p-a"
    )


async def call(handler: Any, tool: str, context: Any = APP_A, **arguments: Any) -> Any:
    """The tool's outcome, its result checked against the public schema."""
    assert not handler.semantic_issues(arguments)
    outcome: ToolOutcome = await handler(invocation_for(context, tool, **arguments))
    if outcome.result is not None:
        assert_valid(_validator(f"{tool}_result"), outcome.result)
    return outcome
