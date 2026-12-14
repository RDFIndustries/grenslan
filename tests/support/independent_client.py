"""A consumer of Grenslan that uses only its public, authorized interfaces.

It knows the service only by its HTTPS base URL, an application bearer token
and the CA that issued the service certificate. REST calls are plain HTTP
requests; MCP calls use the pinned ``mcp`` SDK client over Streamable HTTP.
It imports nothing from Grenslan and no consumer framework, so what it sees is
what any independent consumer would see. TLS is verified against the given
CA only.
"""

from __future__ import annotations

import base64
import contextlib
import json
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import BlobResourceContents

MCP_PROTOCOL_VERSION = "2026-07-28"


class IndependentClient:
    def __init__(self, base_url: str, token: str, ca_file: Path) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._ca_file = ca_file
        self._http: httpx2.AsyncClient | None = None

    def _context(self) -> ssl.SSLContext:
        context = ssl.create_default_context(cafile=str(self._ca_file))
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        return context

    async def __aenter__(self) -> IndependentClient:
        self._http = httpx2.AsyncClient(
            verify=self._context(),
            trust_env=False,
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=30,
        )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx2.AsyncClient:
        if self._http is None:
            raise RuntimeError("use the client as an async context manager")
        return self._http

    async def rest(self, tool: str, arguments: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST the arguments to the tool's REST endpoint; the HTTP status and the JSON envelope."""
        response = await self._client().post(
            f"{self.base_url}/api/v1/tools/{tool}",
            content=json.dumps(arguments),
            headers={"Content-Type": "application/json"},
        )
        body: dict[str, Any] = response.json()
        return response.status_code, body

    @contextlib.asynccontextmanager
    async def _mcp(self) -> AsyncIterator[Client]:
        transport = streamable_http_client(f"{self.base_url}/mcp", http_client=self._client(), terminate_on_close=False)
        async with Client(transport, mode=MCP_PROTOCOL_VERSION) as client:
            yield client

    async def mcp(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call the tool over MCP; its structured content (the result envelope)."""
        async with self._mcp() as client:
            result = await client.call_tool(tool, arguments)
        if result.structured_content is None:
            raise AssertionError(f"{tool}: the MCP result has no structured content")
        return dict(result.structured_content)

    async def read_resource(self, uri: str) -> bytes:
        """MCP ``resources/read`` of ``uri``: the bytes of its one contents item."""
        async with self._mcp() as client:
            result = await client.read_resource(uri)
        (contents,) = result.contents
        if isinstance(contents, BlobResourceContents):
            return base64.b64decode(contents.blob)
        return contents.text.encode()

    async def fetch_artifact(self, url: str) -> tuple[int, bytes]:
        """HTTPS GET of an artifact URL with the bearer token: the HTTP status and the body."""
        target = url if url.startswith("https://") else f"{self.base_url}{url}"
        response = await self._client().get(target)
        return response.status_code, response.content

    async def mcp_tools(self) -> list[str]:
        """The tool names the MCP server lists."""
        async with self._mcp() as client:
            listed = await client.list_tools()
        return [tool.name for tool in listed.tools]


_VOLATILE_OPERATION_FIELDS = {
    "operation_id": "<id>",
    "created_at": "<time>",
    "expires_at": "<time>",
    "updated_at": "<time>",
}


def normalized(envelope: dict[str, Any]) -> dict[str, Any]:
    """The envelope without what legitimately differs per call.

    That is the request ID, operation IDs and times, and the opaque
    continuation cursor, which is issued fresh for each call.
    """
    copy: dict[str, Any] = json.loads(json.dumps(envelope))
    copy.pop("request_id", None)
    result = copy.get("result")
    if isinstance(result, dict) and isinstance(result.get("continuation"), str):
        result["continuation"] = "<cursor>"
    for holder in (copy, copy.get("result") or {}):
        operation = holder.get("operation") if isinstance(holder, dict) else None
        if isinstance(operation, dict):
            for name, placeholder in _VOLATILE_OPERATION_FIELDS.items():
                if name in operation:
                    operation[name] = placeholder
    return copy
