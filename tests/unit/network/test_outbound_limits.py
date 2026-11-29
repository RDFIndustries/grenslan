"""TLS failures, time and size limits and cancellation of the outbound client (PRP-002 §4; AD-398, AD-428).

A failed TLS handshake must send no request. A slow or oversized response
must stop at its limit. A cancelled request must close its connection and
leave the client usable for the next request.
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from boundary_fixtures import attempt, destination, policy
from outbound_fixtures import StaticResolver, fixture_server, plain_fixture_server

from grenslan.network.client import OutboundClient, outbound_ssl_context
from grenslan.network.policy import NetworkPolicy

from tls_fixtures import TlsMaterial, make_tls_material, make_unrelated_ca

LOOPBACK = ["127.0.0.1"]


def _tls_scope(port: int) -> NetworkPolicy:
    return policy(destination("fixture.test", port, private=True))


def _plain_scope(port: int) -> NetworkPolicy:
    return policy(destination("fixture.test", port, "http", private=True), allow_outbound_http=True)


def _resolver() -> StaticResolver:
    return StaticResolver({"fixture.test": LOOPBACK})


def _expired(directory: Path) -> tuple[TlsMaterial, Path]:
    tls = make_tls_material(directory, hostnames=("fixture.test",), expired=True)
    return tls, tls.ca_file


def _not_yet_valid(directory: Path) -> tuple[TlsMaterial, Path]:
    tls = make_tls_material(directory, hostnames=("fixture.test",), not_yet_valid=True)
    return tls, tls.ca_file


def _self_signed(directory: Path) -> tuple[TlsMaterial, Path]:
    tls = make_tls_material(directory, hostnames=("fixture.test",), self_signed=True)
    return tls, tls.ca_file


def _wrong_host(directory: Path) -> tuple[TlsMaterial, Path]:
    tls = make_tls_material(directory, hostnames=("other.test",), ip_addresses=())
    return tls, tls.ca_file


def _unknown_issuer(directory: Path) -> tuple[TlsMaterial, Path]:
    tls = make_tls_material(directory, hostnames=("fixture.test",))
    (directory / "unrelated").mkdir()
    return tls, make_unrelated_ca(directory / "unrelated")


@pytest.mark.parametrize("variant", [_expired, _not_yet_valid, _self_signed, _wrong_host, _unknown_issuer])
async def test_tls_failures_send_no_request(
    tmp_path: Path, variant: Callable[[Path], tuple[TlsMaterial, Path]]
) -> None:
    tls, trusted = variant(tmp_path)
    with fixture_server(tls) as server:
        context = outbound_ssl_context(str(trusted))
        async with OutboundClient(_tls_scope(server.port), resolver=_resolver(), ssl_context=context) as client:
            assert await attempt(client, f"https://fixture.test:{server.port}/") == "tls"
        assert server.routes.seen == []


def _can_serve_tls_1_1(tls: TlsMaterial) -> bool:
    """Whether this host's OpenSSL completes a TLS 1.1 handshake at all, with a client that permits it."""
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    server_context.maximum_version = ssl.TLSVersion.TLSv1_1
    server_context.set_ciphers("ALL:@SECLEVEL=0")
    server_context.load_cert_chain(str(tls.cert_file), str(tls.key_file))
    client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_context.check_hostname = False
    client_context.verify_mode = ssl.CERT_NONE  # a capability probe of the local OpenSSL, never used for requests
    client_context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    client_context.set_ciphers("ALL:@SECLEVEL=0")
    listener = socket.create_server(("127.0.0.1", 0))
    result: dict[str, Any] = {}

    def serve() -> None:
        connection, _ = listener.accept()
        try:
            with server_context.wrap_socket(connection, server_side=True):
                result["ok"] = True
        except (OSError, ssl.SSLError):
            result["ok"] = False

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with (
            socket.create_connection(listener.getsockname(), timeout=2) as raw,
            client_context.wrap_socket(raw) as secured,
        ):
            return secured.version() == "TLSv1.1"
    except (OSError, ssl.SSLError):
        return False
    finally:
        thread.join(2)
        listener.close()


@pytest.mark.filterwarnings("ignore:ssl.TLSVersion.TLSv1_1 is deprecated:DeprecationWarning")
async def test_tls_below_1_2_is_refused(tmp_path: Path) -> None:
    tls = make_tls_material(tmp_path, hostnames=("fixture.test",))
    if not _can_serve_tls_1_1(tls):
        pytest.skip("BLOCKED: OpenSSL here cannot serve TLS 1.1")
    with fixture_server(tls, tls_maximum=ssl.TLSVersion.TLSv1_1) as server:
        context = outbound_ssl_context(str(tls.ca_file))
        async with OutboundClient(_tls_scope(server.port), resolver=_resolver(), ssl_context=context) as client:
            assert await attempt(client, f"https://fixture.test:{server.port}/") == "tls"
        assert server.routes.seen == []


async def test_slow_headers_hit_the_total_deadline() -> None:
    with plain_fixture_server() as server:
        server.routes.slow["/s"] = (3.0, 0.0)
        started = time.monotonic()
        async with OutboundClient(_plain_scope(server.port), resolver=_resolver()) as client:
            assert await attempt(client, f"http://fixture.test:{server.port}/s", timeout=1) == "timeout"
        assert time.monotonic() - started < 2


async def test_trickled_body_hits_the_total_deadline() -> None:
    with plain_fixture_server() as server:
        server.routes.responses["/t"] = (200, [], b"z" * 100)
        server.routes.slow["/t"] = (0.0, 0.2)
        started = time.monotonic()
        async with OutboundClient(_plain_scope(server.port), resolver=_resolver()) as client:
            assert await attempt(client, f"http://fixture.test:{server.port}/t", timeout=1) == "timeout"
        assert time.monotonic() - started < 2


async def test_oversized_body_without_content_length_stops_at_the_limit() -> None:
    with plain_fixture_server() as server:
        server.routes.responses["/big"] = (200, [], b"b" * 2_000_000)
        server.routes.unsized.add("/big")
        async with OutboundClient(
            _plain_scope(server.port), resolver=_resolver(), max_response_bytes=1_000_000
        ) as client:
            assert await attempt(client, f"http://fixture.test:{server.port}/big") == "too_large"


class _StallFirstLookup:
    """Resolves fixture.test to loopback, except that the first lookup never returns."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, host: str, port: int) -> list[str]:
        self.calls += 1
        if self.calls == 1:
            await anyio.sleep_forever()
        return list(LOOPBACK)


@pytest.mark.parametrize("phase", ["connect", "headers", "body"])
async def test_cancel_during_connect_headers_and_body_leaves_the_pool_usable(phase: str) -> None:
    with plain_fixture_server() as server:
        server.routes.slow["/headers"] = (3.0, 0.0)
        server.routes.responses["/body"] = (200, [], b"c" * 200)
        server.routes.slow["/body"] = (0.0, 0.05)
        resolver = _StallFirstLookup() if phase == "connect" else _resolver()
        path = "/" if phase == "connect" else f"/{phase}"
        async with OutboundClient(_plain_scope(server.port), resolver=resolver) as client:
            outcome: list[str] = []
            with anyio.move_on_after(0.5) as scope:
                outcome.append(await attempt(client, f"http://fixture.test:{server.port}{path}", timeout=10))
            assert scope.cancelled_caught
            assert outcome == []
            assert await attempt(client, f"http://fixture.test:{server.port}/after") == "ok:200"
        if phase == "body":
            deadline = time.monotonic() + 5
            while not server.routes.closed and time.monotonic() < deadline:
                await anyio.sleep(0.05)
            assert server.routes.closed == ["/body"]
