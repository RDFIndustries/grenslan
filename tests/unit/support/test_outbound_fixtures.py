"""Sequenced DNS answers, redirect chains and the plain-HTTP fixture server."""

from __future__ import annotations

import http.client
import socket
import ssl
import time
import warnings
from pathlib import Path

import pytest
from netns_fixtures import run_in_namespace
from outbound_fixtures import (
    Routes,
    SequencedResolver,
    add_redirect,
    add_redirect_chain,
    fixture_server,
    legacy_tls_version,
    plain_fixture_server,
)

from tls_fixtures import make_tls_material


def get(port: int, path: str) -> tuple[int, str | None, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.getheader("Location"), response.read()
    finally:
        connection.close()


async def test_sequenced_resolver_answers_in_order_then_repeats() -> None:
    resolver = SequencedResolver({"a.test": [["203.0.113.5"], ["127.0.0.1"]]})
    answers = [await resolver("a.test", 443) for _ in range(3)]
    assert answers == [["203.0.113.5"], ["127.0.0.1"], ["127.0.0.1"]]
    assert resolver.lookups == ["a.test"] * 3


async def test_sequenced_resolver_has_no_address_for_unscripted_names() -> None:
    resolver = SequencedResolver({"a.test": [["203.0.113.5"]]})
    assert await resolver("b.test", 443) == []
    assert resolver.lookups == ["b.test"]


def test_sequenced_resolver_rejects_an_empty_script() -> None:
    with pytest.raises(ValueError, match=r"a\.test"):
        SequencedResolver({"a.test": []})


def test_redirect_chain_reaches_its_final_body() -> None:
    with plain_fixture_server() as server:
        start = add_redirect_chain(server.routes, "/r", 3)
        assert start == "/r/0"
        hops = [get(server.port, path) for path in ("/r/0", "/r/1", "/r/2", "/r/final")]
        assert [status for status, _, _ in hops] == [302, 302, 302, 200]
        assert [location for _, location, _ in hops[:3]] == ["/r/1", "/r/2", "/r/final"]
        assert hops[3][2] == b"done"
        assert [seen.path for seen in server.routes.seen] == ["/r/0", "/r/1", "/r/2", "/r/final"]


def test_redirect_loop_points_back_to_the_start() -> None:
    routes = Routes()
    add_redirect_chain(routes, "/r", 2, status=307, loop=True)
    assert routes.responses["/r/1"] == (307, [("Location", "/r/0")], b"")
    assert "/r/final" not in routes.responses


def test_redirect_chain_needs_at_least_one_hop() -> None:
    with pytest.raises(ValueError, match="length"):
        add_redirect_chain(Routes(), "/r", 0)


def test_add_redirect_keeps_a_malformed_location() -> None:
    with plain_fixture_server() as server:
        add_redirect(server.routes, "/m", "http://[::1", 301)
        assert get(server.port, "/m")[:2] == (301, "http://[::1")


def test_add_redirect_rejects_a_non_redirect_status() -> None:
    with pytest.raises(ValueError, match="200"):
        add_redirect(Routes(), "/m", "/x", 200)


def test_plain_fixture_server_speaks_plain_http() -> None:
    with plain_fixture_server() as server:
        assert get(server.port, "/")[0::2] == (200, b"ok")


def _serve_on_public_address() -> tuple[str, int, bytes]:
    with plain_fixture_server(host="9.9.9.9", port=80) as server:
        with socket.create_connection(("9.9.9.9", 80), timeout=2) as client:
            client.sendall(b"GET /x HTTP/1.0\r\n\r\n")
            reply = client.recv(64)
        return (server.routes.seen[0].path, server.port, reply.split(b"\r\n")[0])


def test_fixture_server_listens_on_a_chosen_address_and_port() -> None:
    path, port, status = run_in_namespace(["9.9.9.9"], _serve_on_public_address)
    assert (path, port) == ("/x", 80)
    assert status.endswith(b"200 OK")


def test_slow_route_delays_headers() -> None:
    with plain_fixture_server() as server:
        server.routes.slow["/s"] = (0.5, 0.0)
        started = time.monotonic()
        status, _, body = get(server.port, "/s")
        assert (status, body) == (200, b"ok")
        assert time.monotonic() - started >= 0.5


def test_trickled_route_spaces_its_body_bytes() -> None:
    with plain_fixture_server() as server:
        server.routes.responses["/t"] = (200, [], b"abcde")
        server.routes.slow["/t"] = (0.0, 0.1)
        started = time.monotonic()
        assert get(server.port, "/t")[2] == b"abcde"
        assert time.monotonic() - started >= 0.4


def test_unsized_route_has_no_content_length() -> None:
    with plain_fixture_server() as server:
        server.routes.responses["/u"] = (200, [], b"x" * 1000)
        server.routes.unsized.add("/u")
        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as client:
            client.sendall(b"GET /u HTTP/1.1\r\nHost: x\r\n\r\n")
            received = b""
            while chunk := client.recv(65536):
                received += chunk
        head, _, body = received.partition(b"\r\n\r\n")
        assert b"content-length" not in head.lower()
        assert body == b"x" * 1000


def test_route_records_a_client_disconnect() -> None:
    with plain_fixture_server() as server:
        server.routes.responses["/t"] = (200, [], b"y" * 200)
        server.routes.slow["/t"] = (0.0, 0.05)
        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as client:
            client.sendall(b"GET /t HTTP/1.1\r\nHost: x\r\n\r\n")
            client.recv(16)
        deadline = time.monotonic() + 5
        while not server.routes.closed and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.routes.closed == ["/t"]


def test_tls_maximum_fixture_completes_a_tls_1_1_handshake(tmp_path: Path) -> None:
    tls = make_tls_material(tmp_path, hostnames=("fixture.test",))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        with fixture_server(tls, tls_maximum=ssl.TLSVersion.TLSv1_1) as server:
            assert legacy_tls_version("127.0.0.1", server.port) == "TLSv1.1"
