"""Disposable check: the browser egress proxy checks every request, not only a connection's first.

Not Grenslan service code or conformance evidence. Sends two absolute-form
plain-HTTP requests on one client connection, the first to a listed
destination and the second to an unlisted one served by the same keep-alive upstream,
and records which requests reached the fixture. The second must not.

Usage (through run.sh): python proxy_check.py
"""

from __future__ import annotations

import json
import socket
import tempfile
import threading
from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import netns_fixtures
from boundary_fixtures import destination, policy
from outbound_fixtures import StaticResolver

from browser_proxy import BrowserProxy
from worker import enter_outer_namespace


@contextmanager
def keep_alive_server() -> Iterator[tuple[int, list[str]]]:
    """A plain HTTP server that keeps every connection open and records each request line."""
    seen: list[str] = []
    listener = socket.create_server(("127.0.0.1", 0))

    def serve(connection: socket.socket) -> None:
        buffered = b""
        with connection:
            connection.settimeout(5)
            try:
                while True:
                    while b"\r\n\r\n" not in buffered:
                        chunk = connection.recv(65536)
                        if not chunk:
                            return
                        buffered += chunk
                    head, _, buffered = buffered.partition(b"\r\n\r\n")
                    seen.append(head.split(b"\r\n", 1)[0].decode())
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok")
            except OSError:
                return

    def accept() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield listener.getsockname()[1], seen
    finally:
        listener.close()


def two_requests(path: Path, port: int) -> bytes:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(str(path))
        client.sendall(f"GET http://listed-http.test:{port}/first HTTP/1.1\r\nHost: listed-http.test:{port}\r\n"
                       f"Proxy-Connection: keep-alive\r\n\r\n"
                       f"GET http://unlisted-http.test:{port}/second HTTP/1.1\r\nHost: unlisted-http.test:{port}\r\n"
                       f"Proxy-Connection: keep-alive\r\n\r\n".encode())
        received = b""
        try:
            while chunk := client.recv(65536):
                received += chunk
        except TimeoutError:
            received += b"<client timeout>"
    return received


async def measure(work: Path) -> dict[str, Any]:
    with keep_alive_server() as (port, seen):
        scope = policy(destination("listed-http.test", port, "http", private=True), allow_outbound_http=True)
        resolver = StaticResolver({"listed-http.test": ["127.0.0.1"], "unlisted-http.test": ["127.0.0.1"]})
        proxy = BrowserProxy(scope, resolver, max_bytes=1 << 20, idle_timeout=3)
        path = work / "egress.sock"
        async with anyio.create_task_group() as tasks:
            await tasks.start(proxy.serve, path)
            received = await anyio.to_thread.run_sync(two_requests, path, port)
            tasks.cancel_scope.cancel()
    return {"upstream_saw": list(seen), "responses_to_client": received.count(b"HTTP/1."),
            "proxy_log": [vars(e) for e in proxy.log],
            "second_request_reached_upstream": any("/second" in line for line in seen)}


def main() -> dict[str, Any]:
    from grenslan.searxng.confine import require_loopback_only

    enter_outer_namespace([])
    require_loopback_only()
    netns_fixtures._in_namespace = True
    with tempfile.TemporaryDirectory(prefix="grenslan-proxy-") as work:
        return anyio.run(measure, Path(work))


if __name__ == "__main__":
    print(json.dumps(main(), indent=2, default=str))
