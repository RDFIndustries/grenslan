"""A synchronous call whose client disconnects is cancelled (EXECUTION-DESIGN.md E5, TC-050)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import ssl
from pathlib import Path

import pytest

from grenslan.service.admission import Admission
from grenslan.service.execution import CancelReason

from ingress_fixtures import TOKEN, RunningServer, running_server
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G18")]

VERSION = "2026-07-28"


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


async def send_and_drop(server: RunningServer, path: str, body: bytes, extra: dict[str, str]) -> None:
    """Send one complete HTTPS request, then close the connection without reading the answer."""
    context = ssl.create_default_context(cafile=str(server.material.ca_file))
    _, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=context, server_hostname="localhost")
    headers = {
        "Host": "localhost",
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        **extra,
    }
    head = f"POST {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
    writer.write(head.encode() + body)
    await writer.drain()
    await asyncio.sleep(0.1)
    writer.close()
    with contextlib.suppress(ssl.SSLError, ConnectionError):
        await writer.wait_closed()


async def signalled(server: RunningServer, index: int = 0) -> CancelReason | None:
    for _ in range(200):
        if len(server.handler.calls) > index and server.handler.calls[index].cancellation.requested():
            return server.handler.calls[index].cancellation.reason
        await asyncio.sleep(0.01)
    return None


def mcp_call() -> tuple[bytes, dict[str, str]]:
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "grenslan-test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "web_search", "arguments": {"query": "q"}, "_meta": meta},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "web_search",
    }
    return json.dumps(body).encode(), headers


async def test_mcp_disconnect_cancels_search(material: TlsMaterial) -> None:
    async with running_server(material, gate=asyncio.Event()) as server:
        body, headers = mcp_call()
        await send_and_drop(server, "/mcp", body, headers)
        assert await signalled(server) is CancelReason.DISCONNECTED


async def test_rest_disconnect_cancels_search_and_releases_its_slot(material: TlsMaterial) -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=1)
    async with running_server(material, gate=asyncio.Event(), admission=admission) as server:
        await send_and_drop(server, "/api/v1/tools/web_search", json.dumps({"query": "q"}).encode(), {})
        assert await signalled(server) is CancelReason.DISCONNECTED
        for _ in range(200):
            if admission.running() == 0:
                break
            await asyncio.sleep(0.01)
        assert admission.running() == 0


async def test_disconnect_while_queued_releases_queue_place(material: TlsMaterial) -> None:
    admission = Admission(max_concurrent=1, max_per_application=1, max_waiting=2)
    gate = asyncio.Event()
    async with running_server(material, gate=gate, admission=admission, max_wait_seconds=10) as server:
        body = json.dumps({"query": "q"}).encode()
        holder = asyncio.create_task(send_and_drop_after(server, body, gate))
        await asyncio.wait_for(server.handler.started.wait(), 5)
        await send_and_drop(server, "/api/v1/tools/web_search", body, {})
        for _ in range(200):
            if admission.waiting() == 0:
                break
            await asyncio.sleep(0.01)
        assert admission.waiting() == 0
        assert admission.running() == 1
        gate.set()
        await holder
        assert len(server.handler.calls) == 1


async def send_and_drop_after(server: RunningServer, body: bytes, gate: asyncio.Event) -> None:
    """Hold the only slot with a request that stays connected until the gate opens."""
    context = ssl.create_default_context(cafile=str(server.material.ca_file))
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=context, server_hostname="localhost")
    head = (
        "POST /api/v1/tools/web_search HTTP/1.1\r\nHost: localhost\r\n"
        f"Authorization: Bearer {TOKEN}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    )
    writer.write(head.encode() + body)
    await writer.drain()
    await reader.readline()
    writer.close()
