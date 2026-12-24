"""A real artifact store and the real native-text processor, for representations derived through the worker."""

from __future__ import annotations

import copy
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactSettings, ArtifactStore, CaptureFacts
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.representations import Derivations, Derived
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

ROOT = Path(__file__).resolve().parents[2]
PAGES = ROOT / "tests" / "unit" / "extraction" / "pages"
SAMPLE = ROOT / "examples" / "providers.yaml"
CONTEXT = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
CAPTURED_AT = 1_800_000_000.0


def require_namespaces() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


def invocation(context: InvocationContext = CONTEXT) -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool="web_read", arguments={}, context=context, principal="p"
    )


@dataclass
class Bench:
    store: ArtifactStore
    service: Derivations
    providers: ProviderSet

    async def capture(
        self,
        data: bytes,
        media_type: str,
        *,
        final_url: str = "https://example.test/page",
        requested_url: str | None = None,
        method: str = "http",
        cache_status: str = "live",
        browser_session_id: str | None = None,
        context: InvocationContext = CONTEXT,
    ) -> dict[str, Any]:
        """Open a capture as web_open records one and publish ``data`` as its original."""
        facts = CaptureFacts(
            method=method,  # type: ignore[arg-type]
            requested_url=requested_url or final_url,
            final_url=final_url,
            captured_at=CAPTURED_AT,
            cache_status=cache_status,  # type: ignore[arg-type]
            browser_session_id=browser_session_id,
        )
        capture = self.store.open_capture(context, facts)

        async def once() -> AsyncIterator[bytes]:
            yield data

        published = await self.store.publish(invocation(context), capture, once(), media_type=media_type)
        assert published.artifact is not None, published.issue
        return published.artifact

    async def derive(self, artifact_id: str, context: InvocationContext = CONTEXT) -> Derived:
        answer = await self.service.representation(invocation(context), artifact_id, timeout=60)
        assert isinstance(answer, Derived), answer
        return answer

    async def content(self, artifact_id: str, context: InvocationContext = CONTEXT) -> bytes:
        async with self.store.deliver(context, artifact_id) as delivery:
            return await delivery.read_all()


@asynccontextmanager
async def bench(root: Path) -> AsyncIterator[Bench]:
    store = ArtifactStore(
        ByteBudget(1 << 28),
        ArtifactSettings(600.0, None, 1 << 28, None),
        fetchable=lambda context: ARTIFACT_TOOL in context.permissions,
        root=root,
    )
    registry = builtin_registry()
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["providers"]["text"] = {"family": "content", "implementation": "native-text", "enabled": True, "limits": {}}
    data["routing"]["content"] = ["text"]
    providers = await ProviderSet.start(
        validate_provider_config(data, registry.specs()), registry, resolver=system_resolver
    )
    try:
        yield Bench(store, Derivations(store, providers), providers)
    finally:
        await providers.shutdown()
        await store.shutdown(drain_seconds=0)


def capture_schema() -> Any:
    """A validator for the public ``Capture`` object."""
    import json

    from jsonschema import Draft202012Validator, FormatChecker

    from grenslan.contracts.registry import PACKAGED_REGISTRY

    document: dict[str, Any] = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
    schema = {"$schema": document["$schema"], "$defs": document["$defs"], **document["$defs"]["Capture"]}
    return Draft202012Validator(schema, format_checker=FormatChecker())
