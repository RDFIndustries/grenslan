"""A model calling Grenslan's tools itself, through a host application's MCP connection.

This sample is for hosts that give a model direct access to Grenslan's tools,
such as a chat application. The host owns the connection: it sends the bearer
credential and the user, agent and instance identity on every request, and the
model never chooses them. The model reads small text artifacts inline. Binary
artifacts never enter its context: the host reads them with MCP
``resources/read``, checks them and saves them, because a model cannot save a
file itself. The model then releases each artifact.

``scripted_run`` stands in for the model with a fixed sequence of tool calls,
so the flow can be run and tested without one. It imports nothing from
Grenslan.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import ssl
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import BlobResourceContents, TextResourceContents

MCP_PROTOCOL_VERSION = "2026-07-28"

SYSTEM_PROMPT_GUIDANCE = """\
Grenslan returns large results as artifacts with grenslan:// URIs.
- To read a text artifact you need, call artifact_get with delivery "inline". If the answer is partial and
  omitted, the text is too large: ask the host to save it instead of retrying.
- Never ask for images, PDFs or other binary artifacts inline. Ask the host to save them; you get a reference back.
- When you have read an artifact's text, or the host confirms it saved the artifact, call artifact_release with
  its URI so Grenslan can free it.
- Your identity is set by the host. You cannot and need not choose a user, agent or instance.
"""
"""Suggested instructions for a model that uses Grenslan's tools directly."""

Save = Callable[[bytes, Mapping[str, Any]], Awaitable[str]]
"""The host's storage: receives an artifact's verified bytes and descriptor, returns the host's reference."""


@dataclass(frozen=True)
class Identity:
    """Who the host's connection acts for. A single-agent host uses the same values for every connection."""

    user_id: str
    agent_id: str
    instance_id: str

    def headers(self) -> dict[str, str]:
        """All three identity headers; Grenslan fills a missing one from the credential, changing the owner."""
        return {
            "Grenslan-User-Id": self.user_id,
            "Grenslan-Agent-Id": self.agent_id,
            "Grenslan-Instance-Id": self.instance_id,
        }


def tls_context(ca_file: Path) -> ssl.SSLContext:
    """TLS 1.3, verified against the deployment's CA (Python 3.15 or OpenSSL 3.5 for the hybrid key exchange)."""
    context = ssl.create_default_context(cafile=str(ca_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    return context


class Host:
    """The host application's MCP connection to Grenslan, carrying its credential and identity."""

    def __init__(self, base_url: str, token: str, ca_file: Path, identity: Identity) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._ca_file = ca_file
        self._identity = identity
        self._mcp: Client | None = None
        self._stack = contextlib.AsyncExitStack()

    async def __aenter__(self) -> Host:
        headers = {"Authorization": f"Bearer {self._token}", **self._identity.headers()}
        http = httpx2.AsyncClient(verify=tls_context(self._ca_file), trust_env=False, headers=headers, timeout=60)
        await self._stack.enter_async_context(http)
        transport = streamable_http_client(f"{self._base_url}/mcp", http_client=http, terminate_on_close=False)
        self._mcp = await self._stack.enter_async_context(Client(transport, mode=MCP_PROTOCOL_VERSION))
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._stack.__aexit__(exc_type, exc, traceback)
        self._mcp = None

    def _client(self) -> Client:
        if self._mcp is None:
            raise RuntimeError("use the host as an async context manager")
        return self._mcp

    async def tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Run a model's tool call; Grenslan's result envelope."""
        result = await self._client().call_tool(name, dict(arguments))
        if result.structured_content is None:
            raise RuntimeError(f"{name}: the MCP result carries no result envelope")
        return dict(result.structured_content)

    async def save_resource(self, artifact: Mapping[str, Any], save: Save) -> str:
        """Read an artifact with MCP ``resources/read``, check its SHA-256 and save it; the host's reference.

        Raises ``ValueError`` when the bytes do not match the descriptor, and
        the MCP error when the read is refused (another owner's or an unknown
        URI answers "resource not found"; an artifact over the MCP read limit
        must be downloaded over HTTPS instead).
        """
        read = await self._client().read_resource(str(artifact["uri"]), cache_mode="bypass")
        (item,) = read.contents
        if isinstance(item, TextResourceContents):
            data = item.text.encode("utf-8")
        elif isinstance(item, BlobResourceContents):
            data = base64.b64decode(item.blob, validate=True)
        else:
            raise ValueError("the resource read returned no contents")
        if hashlib.sha256(data).hexdigest() != str(artifact["sha256"]).lower():
            raise ValueError("the resource's bytes do not match the artifact's sha256")
        return await save(data, artifact)


@dataclass(frozen=True)
class Step:
    """One step of a run: a tool call the model made and what it saw, or something the host did."""

    actor: Literal["model", "host"]
    action: str
    detail: dict[str, Any] = field(default_factory=dict)


async def scripted_run(host: Host, url: str, save: Save, *, inline_limit: int | None = None) -> list[Step]:
    """Observe ``url`` the way a model following ``SYSTEM_PROMPT_GUIDANCE`` would; the steps taken.

    Text artifacts are read inline, with ``inline_limit`` as the call's
    ``max_output_bytes`` when given. A text that does not fit, and every binary
    artifact, is saved by the host. Every artifact is released afterwards.
    """
    steps: list[Step] = []

    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        envelope = await host.tool(name, arguments)
        steps.append(Step("model", name, {**arguments, "status": envelope.get("status")}))
        return envelope

    created = await call("browser_session_create", {})
    session = created["result"]["session"]["browser_session_id"]
    try:
        await call("browser_navigate", {"browser_session_id": session, "url": url})
        observed = await call(
            "browser_observe", {"browser_session_id": session, "include": ["text", "dom", "screenshot"]}
        )
        for artifact in observed.get("result", {}).get("artifacts", []):
            uri = artifact["uri"]
            read = False
            if str(artifact["media_type"]).startswith("text/"):
                arguments: dict[str, Any] = {"artifact_uri": uri, "delivery": "inline"}
                if inline_limit is not None:
                    arguments["execution"] = {"max_output_bytes": inline_limit}
                answer = await host.tool("artifact_get", arguments)
                detail: dict[str, Any] = {**arguments, "status": answer.get("status")}
                if answer.get("status") == "completed":
                    detail["text"] = answer["result"]["content"][0]["text"]
                    read = True
                steps.append(Step("model", "artifact_get", detail))
            if not read:
                reference = await host.save_resource(artifact, save)
                steps.append(Step("host", "save_resource", {"artifact_uri": uri, "reference": reference}))
            await call("artifact_release", {"artifact_uri": uri})
    finally:
        await call("browser_session_close", {"browser_session_id": session})
    return steps


async def _main(url: str) -> int:
    saved_dir = Path("saved")
    saved_dir.mkdir(exist_ok=True)

    async def save(data: bytes, artifact: Mapping[str, Any]) -> str:
        suffix = {"text/html": ".html", "image/png": ".png"}.get(str(artifact["media_type"]), ".bin")
        target = saved_dir / (str(artifact["sha256"])[:16] + suffix)
        target.write_bytes(data)
        return str(target)

    identity = Identity("example-user", "example-model", f"chat-{os.getpid()}")
    async with Host(
        os.environ["GRENSLAN_URL"], os.environ["GRENSLAN_TOKEN"], Path(os.environ["GRENSLAN_CA_FILE"]), identity
    ) as host:
        steps = await scripted_run(host, url, save)
    for step in steps:
        print(json.dumps({"actor": step.actor, "action": step.action, **step.detail}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1])))
