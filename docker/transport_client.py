"""Consumer checks for docker/transport-test.sh, run with the image's Python inside the test's containers.

Usage: python -I transport_client.py CHECK

inbound    Reads GRENSLAN_URL (https://host:port), TOKEN, CA and TOOLS (the contract's tool names). Over TLS
           1.3 with the hybrid exchange, an MCP client discovers the tools the credential is offered and calls
           tools added by every milestone; an uploaded file comes back byte for byte through REST, the artifact
           route and MCP ``resources/read``.
           Plaintext HTTP, TLS 1.2, a classical-only key exchange and the deprecated HTTP+SSE transport get no
           answer from any of those paths.
outbound   Reads TOKEN, CA and GRENSLAN_URL. Opens four internal pages through direct retrieval and the browser;
           docker/transport-test.sh reads the groups they negotiated from the servers' logs.
searxng    Run with the bundled SearXNG's own Python. Fetches the URLs given in SITES (space-separated) with
           SearXNG's outbound client, built as the settings Grenslan generates build it, trusting CA.

It uses the standard library, the HTTP client and the MCP SDK, and imports nothing from Grenslan. Each check prints
one line per assertion and exits nonzero at the first failure.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import socket
import ssl
import sys
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

MCP_PROTOCOL_VERSION = "2026-07-28"
HYBRID = "X25519MLKEM768"


def check(condition: bool, message: str, detail: object = "") -> None:
    if not condition:
        raise SystemExit(f"failed: {message}: {json.dumps(detail, default=str)[:800] if detail != '' else ''}")
    print(f"ok: {message}")


def _address() -> tuple[str, int]:
    url = urlsplit(os.environ["GRENSLAN_URL"])
    return url.hostname or "", url.port or 443


def _context() -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=os.environ["CA"])
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    return context


def _handshake(context: ssl.SSLContext) -> tuple[str | None, str | None]:
    """The protocol and key-exchange group a TLS connection with ``context`` negotiates."""
    host, port = _address()
    with socket.create_connection((host, port), 10) as raw, context.wrap_socket(raw, server_hostname=host) as tls:
        return tls.version(), tls.group()


def _refused(context: ssl.SSLContext) -> bool:
    try:
        _handshake(context)
    except ssl.SSLError, ConnectionError:
        return True
    return False


def _plaintext(request: bytes) -> bytes:
    """What the service answers to an HTTP request sent without TLS to its port."""
    host, port = _address()
    with socket.create_connection((host, port), 10) as raw:
        raw.sendall(request)
        raw.settimeout(10)
        received = b""
        with contextlib.suppress(TimeoutError, ConnectionError):
            while chunk := raw.recv(65536):
                received += chunk
    return received


def _plaintext_request(method: str, path: str, body: bytes = b"", content_type: str = "application/json") -> bytes:
    host, _ = _address()
    head = (
        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nAuthorization: Bearer {os.environ['TOKEN']}\r\n"
        f"Content-Type: {content_type}\r\nAccept: application/json, text/event-stream\r\n"
        f"Mcp-Protocol-Version: {MCP_PROTOCOL_VERSION}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    return _plaintext(head.encode() + body)


def _unanswered(answer: bytes, secret: bytes = b"") -> bool:
    """No HTTP success, no envelope, no JSON-RPC result and none of the protected bytes in what came back."""
    if answer.startswith((b"HTTP/1.1 2", b"HTTP/1.0 2")):
        return False
    markers = [b'"status"', b'"jsonrpc"', b'"result"', b'"artifact"']
    return not any(marker in answer for marker in markers) and (not secret or secret not in answer)


def _documents() -> tuple[bytes, bytes]:
    """A two-page PDF and a PNG of its first page."""
    import pymupdf

    document = pymupdf.open()
    for number in (1, 2):
        page = document.new_page()
        page.insert_text((72, 72), f"Transport check page {number}: the readings were within range.", fontsize=12)
    pdf = document.tobytes()
    png = document[0].get_pixmap(dpi=72).tobytes("png")
    return pdf, png


async def inbound() -> None:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.types import BlobResourceContents

    base = os.environ["GRENSLAN_URL"].rstrip("/")
    token = os.environ["TOKEN"]

    version, group = _handshake(_context())
    check((version, group) == ("TLSv1.3", HYBRID), "a default client negotiates TLS 1.3 with the hybrid group", group)
    legacy_tls = ssl.create_default_context(cafile=os.environ["CA"])
    legacy_tls.maximum_version = ssl.TLSVersion.TLSv1_2
    check(_refused(legacy_tls), "a TLS 1.2 client is refused")
    classical = _context()
    classical.set_groups("X25519:secp256r1:secp384r1")
    check(_refused(classical), "a TLS 1.3 client offering only classical groups is refused")
    check(_refused(ssl.create_default_context()), "a client that does not trust the service's CA refuses it")

    http = httpx2.AsyncClient(
        verify=_context(), trust_env=False, headers={"Authorization": f"Bearer {token}"}, timeout=300
    )

    @contextlib.asynccontextmanager
    async def mcp() -> AsyncIterator[Client]:
        transport = streamable_http_client(f"{base}/mcp", http_client=http, terminate_on_close=False)
        async with Client(transport, mode=MCP_PROTOCOL_VERSION) as client:
            yield client

    async def rest(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = await http.post(f"{base}/api/v1/tools/{tool}", json=arguments)
        check(response.status_code == 200, f"REST {tool} answers 200", response.text[:400])
        envelope: dict[str, Any] = response.json()
        return envelope

    async def upload(content: bytes, name: str) -> str:
        response = await http.post(
            f"{base}/api/v1/uploads",
            content=content,
            headers={"Content-Type": "application/octet-stream", "Grenslan-File-Name": name},
        )
        check(response.status_code == 201, f"{name} is uploaded over REST", response.text[:400])
        return str(response.json()["artifact"]["uri"])

    async with http:
        capabilities = (await rest("capabilities_get", {}))["result"]["capabilities"]
        contract = set(os.environ["TOOLS"].split())
        offered = {item["name"] for item in capabilities if item.get("status") == "enabled"} & contract
        pdf, png = _documents()
        pdf_uri = await upload(pdf, "transport.pdf")
        png_uri = await upload(png, "transport.png")

        async with mcp() as client:
            listed = (await client.list_tools()).tools
            names = {tool.name for tool in listed}
            check(offered <= names, "MCP lists every tool capabilities_get reports enabled", sorted(offered - names))
            check(names <= contract, "MCP lists only tools of the contract", sorted(names - contract))
            check(all(tool.input_schema and tool.output_schema for tool in listed), "each listed tool has schemas")
            calls = {
                "capabilities_get": {},
                "document_read": {"artifact_uri": pdf_uri, "max_items": 20},
                "document_find": {"artifact_uri": pdf_uri, "query": "readings"},
                "image_inspect": {"artifact_uri": png_uri},
                "artifact_get": {"artifact_uri": pdf_uri},
            }
            for tool, arguments in calls.items():
                result = await client.call_tool(tool, arguments)
                envelope = result.structured_content or {}
                check(
                    not result.is_error and envelope.get("status") in ("completed", "partial"),
                    f"MCP tools/call {tool} completes",
                    envelope.get("issues"),
                )
            read = await client.read_resource(pdf_uri)
            (contents,) = read.contents
            body = base64.b64decode(contents.blob) if isinstance(contents, BlobResourceContents) else b""
            check(body == pdf, "MCP resources/read returns the uploaded bytes")

        download = (await rest("artifact_get", {"artifact_uri": pdf_uri, "delivery": "download"}))["result"]
        url = str(download["download_url"])
        fetched = await http.get(url)
        check(fetched.status_code == 200 and fetched.content == pdf, "the artifact route returns the uploaded bytes")

        # Deprecated HTTP+SSE transport, and an initialize naming an older protocol revision.
        sse = await http.get(f"{base}/sse", headers={"Accept": "text/event-stream"})
        check(
            sse.status_code != 200 and "event-stream" not in sse.headers.get("content-type", ""),
            "the HTTP+SSE endpoint does not exist",
            sse.status_code,
        )
        messages = await http.post(f"{base}/messages?sessionId=1", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        check(
            messages.status_code not in (200, 202), "the HTTP+SSE message endpoint does not exist", messages.status_code
        )
        stream = await http.get(f"{base}/mcp", headers={"Accept": "text/event-stream"})
        check(stream.status_code == 405, "a GET stream on the MCP endpoint is not offered", stream.status_code)
        old = await http.post(
            f"{base}/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "x", "version": "0"},
                },
            },
            headers={"Accept": "application/json, text/event-stream"},
        )
        check(
            old.status_code == 400 and "mcp-session-id" not in old.headers,
            "an initialize naming the 2024-11-05 revision gets no session",
            old.status_code,
        )

    path = urlsplit(url).path
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": pdf_uri}}
    tool_call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "capabilities_get", "arguments": {}},
    }
    plaintext = {
        "REST tool call": _plaintext_request("POST", "/api/v1/tools/capabilities_get", b"{}"),
        "MCP tools/call": _plaintext_request("POST", "/mcp", json.dumps(tool_call).encode()),
        "MCP resources/read": _plaintext_request("POST", "/mcp", json.dumps(rpc).encode()),
        "artifact route": _plaintext_request("GET", path),
        "upload": _plaintext_request("POST", "/api/v1/uploads", b"plaintext", "application/octet-stream"),
        "HTTP+SSE endpoint": _plaintext_request("GET", "/sse"),
    }
    for name, answer in plaintext.items():
        check(
            _unanswered(answer, pdf[:64]),
            f"plaintext HTTP to the {name} gets no answer",
            answer[:200].decode("latin-1"),
        )


def outbound() -> None:
    import http.client

    host, port = _address()

    def web_open(url: str, route: str) -> dict[str, Any]:
        connection = http.client.HTTPSConnection(host, port, context=_context(), timeout=300)
        body = json.dumps({"url": url, "route": route, "representation": "text", "freshness": "fresh_independent"})
        connection.request(
            "POST",
            "/api/v1/tools/web_open",
            body=body,
            headers={"Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        envelope: dict[str, Any] = json.loads(response.read() or b"{}")
        return envelope

    for site in ("docs", "wiki"):
        for route in ("http", "browser"):
            envelope = web_open(f"https://{site}.internal.example/report-{route}", route)
            check(
                envelope.get("status") == "completed"
                and "Internal quarterly report" in json.dumps(envelope.get("result")),
                f"{site}.internal.example is opened through route {route}",
                envelope.get("issues"),
            )


def searxng() -> None:
    sys.path.insert(0, "/opt/grenslan/searxng/src")
    from searx.network.client import new_client  # type: ignore[import-not-found]

    async def fetch(url: str) -> int:
        # As the settings Grenslan writes for the bundled SearXNG: HTTPS only, HTTP/1.1, verification on, and
        # SearXNG's default client identity. The proxy those settings name tunnels TLS without terminating it.
        client = new_client(
            enable_http=False,
            verify=os.environ["CA"],
            enable_http2=False,
            enable_http3=False,
            max_connections=1,
            proxies={},
            local_address=None,
            max_redirects=0,
        )
        try:
            response = await client.get(url)
            return int(response.status_code)
        finally:
            await client.aclose()

    for url in os.environ["SITES"].split():
        status = asyncio.run(fetch(url))
        check(status == 200, f"SearXNG's outbound client fetches {url}", status)


CHECKS = {"inbound": lambda: asyncio.run(inbound()), "outbound": outbound, "searxng": searxng}

if __name__ == "__main__":
    CHECKS[sys.argv[1]]()
