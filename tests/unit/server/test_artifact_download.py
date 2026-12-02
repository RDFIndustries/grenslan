"""The artifact download route driven directly over ASGI, for transport timings a real client cannot pin down."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from grenslan.contracts.registry import ToolRegistry
from grenslan.server.app import _ArtifactDownload
from grenslan.server.auth import ApplicationCredential, CredentialStore, token_digest
from grenslan.server.authenticator import Authenticator
from grenslan.server.security_events import SecurityLog
from grenslan.service.artifact_tools import ArtifactGetHandler
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactSettings, ArtifactStore, CaptureFacts
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, Invocation, ToolDispatcher
from grenslan.service.profiles import profile_tools

TOKEN = "test-token-" + "t" * 32
CREDENTIAL = ApplicationCredential(
    credential_id="owner",
    application_id="app-a",
    token_sha256=token_digest(TOKEN),
    permissions=frozenset({ARTIFACT_TOOL}),
    delegation=False,
    user_id="user-1",
    agent_id=None,
    instance_id=None,
)
CONTEXT = InvocationContext("app-a", "user-1", None, None, permissions=frozenset({ARTIFACT_TOOL}))
DATA = b"retained bytes, sent in full"
LIFETIME_SECONDS = 600.0
GRACE_SECONDS = 5.0


class GrantedPermissions:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


@pytest.fixture
async def route(tmp_path: Path) -> AsyncIterator[tuple[_ArtifactDownload, ArtifactStore]]:
    authenticator = Authenticator(CredentialStore([CREDENTIAL]), None)
    settings = ArtifactSettings(LIFETIME_SECONDS, GRACE_SECONDS, 1_000_000, None)
    store = ArtifactStore(
        ByteBudget(1_000_000),
        settings,
        fetchable=lambda context: ARTIFACT_TOOL in context.permissions,
        root=tmp_path,
        reach=authenticator,
    )
    dispatcher = ToolDispatcher(
        ToolRegistry.load(),
        handlers={ARTIFACT_TOOL: ArtifactGetHandler(store, {"max_output_bytes": 1000, "timeout_ms": 30_000})},
        policy=GrantedPermissions(),
        profile=profile_tools("full"),
        max_request_bytes=65536,
        argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        cancel_grace_seconds=0.5,
        admission=None,
        max_wait_seconds=1.0,
    )
    security = SecurityLog(max_events_per_window=1000, window_seconds=60.0)
    try:
        yield _ArtifactDownload(dispatcher, authenticator, store, security, stall_seconds=5.0), store
    finally:
        await store.shutdown(drain_seconds=0)


async def publish(store: ArtifactStore) -> str:
    invocation = Invocation("req_publish", "artifact_get", {}, CONTEXT, principal=CREDENTIAL)
    url = "https://example.test/report"
    capture = store.open_capture(CONTEXT, CaptureFacts("http", url, url, time.time()))

    async def chunks() -> AsyncIterator[bytes]:
        yield DATA

    published = await store.publish(invocation, capture, chunks(), media_type="text/plain")
    assert published.artifact is not None, published.issue
    return str(published.artifact["artifact_id"])


def scope_for(artifact_id: str) -> dict[str, Any]:
    return {
        "type": "http",
        "method": "GET",
        "path": f"/api/v1/artifacts/{artifact_id}",
        "headers": [(b"authorization", b"Bearer " + TOKEN.encode())],
        "client": ("127.0.0.1", 50000),
        "path_params": {"artifact_id": artifact_id},
    }


class Connection:
    """An ASGI connection whose client can go away while the final body message is being sent.

    With ``drop_on_final_send``, the final send behaves as a server's does when
    the client disconnects while that send waits for the socket to drain: the
    disconnect is seen by whoever is receiving, then the send returns normally.
    """

    def __init__(self, *, drop_on_final_send: bool) -> None:
        self.drop_on_final_send = drop_on_final_send
        self.sent: list[dict[str, Any]] = []
        self._gone = asyncio.Event()
        self._disconnect_seen = False

    async def receive(self) -> dict[str, Any]:
        await self._gone.wait()
        self._disconnect_seen = True
        return {"type": "http.disconnect"}

    async def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        if self.drop_on_final_send and message["type"] == "http.response.body" and not message["more_body"]:
            self._gone.set()
            with anyio.CancelScope(shield=True):
                while not self._disconnect_seen:
                    await asyncio.sleep(0)

    @property
    def body(self) -> bytes:
        return b"".join(message.get("body", b"") for message in self.sent if message["type"] == "http.response.body")


def expires_at(store: ArtifactStore, artifact_id: str) -> str:
    artifact = store.describe(CONTEXT, artifact_id).artifact
    assert artifact is not None
    return str(artifact["expires_at"])


async def test_a_disconnect_after_the_final_send_is_not_a_delivery(
    route: tuple[_ArtifactDownload, ArtifactStore],
) -> None:
    download, store = route
    artifact_id = await publish(store)
    full_life = expires_at(store, artifact_id)

    dropped = Connection(drop_on_final_send=True)
    await download(scope_for(artifact_id), dropped.receive, dropped.send)  # type: ignore[arg-type]
    assert dropped.sent[0]["status"] == 200
    assert dropped.body == DATA
    # The client went away before the response was complete, so the artifact keeps its full life.
    assert expires_at(store, artifact_id) == full_life

    kept = Connection(drop_on_final_send=False)
    await download(scope_for(artifact_id), kept.receive, kept.send)  # type: ignore[arg-type]
    assert kept.body == DATA
    # A complete response is a delivery: the artifact now ends after the delivery grace.
    assert expires_at(store, artifact_id) < full_life
