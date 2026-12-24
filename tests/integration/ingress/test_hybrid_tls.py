"""The consumer endpoint requires TLS 1.3 with a hybrid key exchange, through the real listener (AD-428, T-515).

Each test starts the HTTPS service under uvicorn and connects to its port.
A client that offers only a classical group, or only TLS 1.2, is refused
during the handshake; a refusal leaves the listener serving the next client
and writes no warning or error trace to the server's logs. The listener
closes a refused handshake without sending a TLS alert, so a plain ``ssl``
client reports an unexpected end of file (``ssl.SSLEOFError``).
"""

from __future__ import annotations

import asyncio
import logging
import socket
import ssl
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from independent_client import IndependentClient
from ingress_fixtures import TOKEN, RunningServer, running_server
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.integration, pytest.mark.gate("F-G02", "F-G03", "I-G05")]


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


@pytest.fixture
async def server(material: TlsMaterial) -> AsyncIterator[RunningServer]:
    async with running_server(material) as running:
        yield running


@pytest.fixture
def server_logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Capture uvicorn's and asyncio's records; uvicorn's loggers do not propagate to the root logger."""
    uvicorn_logger = logging.getLogger("uvicorn")
    uvicorn_logger.addHandler(caplog.handler)
    caplog.set_level(logging.DEBUG, logger="asyncio")
    try:
        yield caplog
    finally:
        uvicorn_logger.removeHandler(caplog.handler)


def _handshake_group(port: int, context: ssl.SSLContext) -> str | None:
    with (
        socket.create_connection(("127.0.0.1", port), timeout=10) as raw,
        context.wrap_socket(raw, server_hostname="localhost") as connection,
    ):
        return connection.group()


async def negotiated_group(port: int, context: ssl.SSLContext) -> str | None:
    """Complete a TLS handshake with the listener from a plain ``ssl`` socket; the negotiated key exchange group."""
    return await asyncio.to_thread(_handshake_group, port, context)


async def assert_listener_serves(server: RunningServer) -> None:
    async with IndependentClient(server.base_url, TOKEN, server.material.ca_file) as consumer:
        assert await consumer.mcp_tools() == ["web_search"]
        status, envelope = await consumer.rest("web_search", {"query": "fixture"})
    assert status == 200
    assert envelope["status"] == "completed"


def assert_no_warning_or_trace(logs: pytest.LogCaptureFixture) -> None:
    serious = [record for record in logs.records if record.levelno >= logging.WARNING or record.exc_info]
    assert serious == [], [record.getMessage() for record in serious]


async def test_mcp_and_rest_work_over_hybrid_tls(server: RunningServer) -> None:
    assert await negotiated_group(server.port, server.material.client_context()) == "X25519MLKEM768"
    await assert_listener_serves(server)


async def test_a_classical_only_client_is_refused_at_the_handshake(
    server: RunningServer, server_logs: pytest.LogCaptureFixture
) -> None:
    classical = server.material.client_context()
    classical.set_groups("X25519")
    with pytest.raises(ssl.SSLEOFError):
        await negotiated_group(server.port, classical)
    await assert_listener_serves(server)
    assert_no_warning_or_trace(server_logs)


async def test_a_tls_1_2_client_is_refused_at_the_handshake(
    server: RunningServer, server_logs: pytest.LogCaptureFixture
) -> None:
    tls_1_2 = ssl.create_default_context(cafile=str(server.material.ca_file))
    tls_1_2.maximum_version = ssl.TLSVersion.TLSv1_2
    with pytest.raises(ssl.SSLEOFError):
        await negotiated_group(server.port, tls_1_2)
    await assert_listener_serves(server)
    assert_no_warning_or_trace(server_logs)
