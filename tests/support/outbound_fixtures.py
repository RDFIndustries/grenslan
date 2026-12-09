"""Loopback HTTP(S) servers, substitutable resolvers and redirect routes for outbound-enforcement tests.

Servers listen on 127.0.0.1 by default. Tests reach them through destinations
that explicitly allow a private address, so nothing here touches a real
network. Another ``host`` is only for use inside a private network namespace
(``netns_fixtures``), where that address exists only on the namespace's
loopback interface.
"""

from __future__ import annotations

import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tls_fixtures import TlsMaterial


@dataclass
class SeenRequest:
    """A request the server read; ``received`` is the ``time.monotonic()`` at which it was read."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes
    received: float = field(default_factory=time.monotonic)


Generated = tuple[int, list[tuple[str, str]], int, Iterable[bytes]]
"""A generated response: status, headers, the body's length and its chunks."""


@dataclass
class Routes:
    """Responses by path: (status, headers, body). Unknown paths return 200 "ok".

    ``slow`` delays a path: (seconds before the headers, seconds between body
    bytes). A path in ``unsized`` is sent without ``Content-Length``, its end
    marked only by closing the connection. A path in ``truncated`` declares
    its full ``Content-Length`` but sends only the first half of the body
    before closing. ``closed`` records each path whose client went away
    before the body was fully written.

    ``generated`` answers a path, matched without its query, by calling its
    function with the request's full path: it gives the status, the headers,
    the body's length and the body's chunks, which are written as they are
    produced, so a large body is never held whole.

    When the server stops, ``stopping`` cuts every remaining delay short and
    the handler ends without writing more, so no handler thread outlives the
    server (a thread left running would make a later ``fork()`` in the test
    process unsafe).
    """

    responses: dict[str, tuple[int, list[tuple[str, str]], bytes]] = field(default_factory=dict)
    seen: list[SeenRequest] = field(default_factory=list)
    slow: dict[str, tuple[float, float]] = field(default_factory=dict)
    unsized: set[str] = field(default_factory=set)
    truncated: set[str] = field(default_factory=set)
    closed: list[str] = field(default_factory=list)
    generated: dict[str, Callable[[str], Generated]] = field(default_factory=dict)
    stopping: threading.Event = field(default_factory=threading.Event)
    handlers: set[threading.Thread] = field(default_factory=set)
    connections: int = 0
    failed_handshakes: int = 0
    groups: list[str | None] = field(default_factory=list)


class _Handler(BaseHTTPRequestHandler):
    routes: Routes

    def setup(self) -> None:
        super().setup()
        if isinstance(self.request, ssl.SSLSocket):
            self.routes.groups.append(self.request.group())

    def _serve(self) -> None:
        thread = threading.current_thread()
        self.routes.handlers.add(thread)
        try:
            self._respond()
        finally:
            self.routes.handlers.discard(thread)

    def _respond(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.routes.seen.append(
            SeenRequest(self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body)
        )
        generate = self.routes.generated.get(self.path.partition("?")[0])
        if generate is not None:
            self._generated(*generate(self.path))
            return
        status, headers, payload = self.routes.responses.get(self.path, (200, [], b"ok"))
        before_headers, between_bytes = self.routes.slow.get(self.path, (0.0, 0.0))
        if before_headers and self.routes.stopping.wait(before_headers):
            self.close_connection = True
            return
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        if self.path not in self.routes.unsized:
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.path in self.routes.truncated:
            payload = payload[: len(payload) // 2]
            self.close_connection = True
        try:
            if between_bytes:
                for index in range(len(payload)):
                    self.wfile.write(payload[index : index + 1])
                    self.wfile.flush()
                    if self.routes.stopping.wait(between_bytes):
                        self.close_connection = True
                        return
            else:
                self.wfile.write(payload)
            self.wfile.flush()
        except OSError:
            self.routes.closed.append(self.path)
            self.close_connection = True

    def _generated(self, status: int, headers: list[tuple[str, str]], length: int, chunks: Iterable[bytes]) -> None:
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(length))
        self.end_headers()
        try:
            for chunk in chunks:
                if self.routes.stopping.is_set():
                    self.close_connection = True
                    return
                self.wfile.write(chunk)
            self.wfile.flush()
        except OSError:
            self.routes.closed.append(self.path)
            self.close_connection = True

    do_GET = _serve
    do_POST = _serve
    do_PUT = _serve
    do_PATCH = _serve
    do_DELETE = _serve

    def log_message(self, format: str, *args: object) -> None:
        pass


@dataclass
class FixtureServer:
    port: int
    routes: Routes


@contextmanager
def fixture_server(
    tls: TlsMaterial | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    tls_maximum: ssl.TLSVersion | None = None,
    groups: str | None = None,
) -> Iterator[FixtureServer]:
    """Serve ``Routes`` over HTTP, or HTTPS with ``tls``.

    ``tls_maximum`` caps the version the server offers. ``groups`` restricts
    its key-exchange groups, for example ``"X25519"`` for a classical-only
    peer; ``routes.groups`` records the group each connection negotiated and
    ``routes.connections`` counts every accepted connection and
    ``routes.failed_handshakes`` those whose TLS handshake failed.
    """
    routes = Routes()
    handler = type("Handler", (_Handler,), {"routes": routes})
    server_class = _IPv6Server if ":" in host else _CountingServer
    server = server_class((host, port), handler)
    server.routes = routes
    if tls is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2 if tls_maximum is None else ssl.TLSVersion.MINIMUM_SUPPORTED
        if tls_maximum is not None:
            context.maximum_version = tls_maximum
            # OpenSSL 3 offers TLS 1.0 and 1.1 only at security level 0.
            context.set_ciphers("ALL:@SECLEVEL=0")
        if groups is not None:
            context.set_groups(groups)
        context.load_cert_chain(str(tls.cert_file), str(tls.key_file))
        server.tls_context = context
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield FixtureServer(server.server_address[1], routes)
    finally:
        server.shutdown()
        routes.stopping.set()
        deadline = time.monotonic() + _HANDLER_STOP_SECONDS
        for running in list(routes.handlers):
            running.join(max(0.0, deadline - time.monotonic()))
        server.server_close()


_HANDLER_STOP_SECONDS = 5.0
"""How long a stopping server waits for its handler threads; a handler still reading a request may stay longer."""


_HANDSHAKE_SECONDS = 10.0
"""How long the server waits for a client's TLS handshake on its accepting thread before dropping the connection."""


class _CountingServer(ThreadingHTTPServer):
    """Counts every accepted TCP connection, and every TLS handshake that fails, before any request is read.

    The TLS handshake happens here rather than on a wrapped listening socket,
    so that an attempt whose handshake fails is still counted.
    """

    routes: Routes
    tls_context: ssl.SSLContext | None = None

    def get_request(self) -> tuple[socket.socket, object]:
        raw, address = self.socket.accept()
        self.routes.connections += 1
        if self.tls_context is None:
            return raw, address
        # The handshake runs on the accepting thread, so a client that connects and then sends nothing (one cut
        # short by its deadline before its handshake began) must not hold that thread, and the server's shutdown,
        # for ever.
        raw.settimeout(_HANDSHAKE_SECONDS)
        try:
            wrapped = self.tls_context.wrap_socket(raw, server_side=True)
            wrapped.settimeout(None)
            return wrapped, address
        except OSError:
            self.routes.failed_handshakes += 1
            raw.close()
            raise

    def handle_error(self, request: object, client_address: object) -> None:
        """Ignore a client that went away mid-request; report every other failure as the base class does."""
        if isinstance(sys.exception(), BrokenPipeError | ConnectionResetError):
            return
        super().handle_error(request, client_address)  # type: ignore[arg-type]


class _IPv6Server(_CountingServer):
    address_family = socket.AF_INET6


class StaticResolver:
    """Answers from a fixed table and counts lookups; unknown names have no address."""

    def __init__(self, table: dict[str, list[str]]) -> None:
        self.table = table
        self.lookups: list[str] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.lookups.append(host)
        return list(self.table.get(host, []))


class SequencedResolver:
    """Answers each name from a script, one answer per lookup; the last answer repeats.

    Changing answers between lookups simulate DNS changes and rebinding.
    Unscripted names have no address. Every lookup is recorded.
    """

    def __init__(self, script: Mapping[str, Sequence[Sequence[str]]]) -> None:
        for name, answers in script.items():
            if not answers:
                raise ValueError(f"the script for {name} needs at least one answer")
        self._script = {name: [list(answer) for answer in answers] for name, answers in script.items()}
        self._next: dict[str, int] = {}
        self.lookups: list[str] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.lookups.append(host)
        answers = self._script.get(host)
        if answers is None:
            return []
        index = self._next.get(host, 0)
        self._next[host] = min(index + 1, len(answers) - 1)
        return list(answers[index])


REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})


def add_redirect(routes: Routes, path: str, location: str, status: int = 302) -> None:
    """Serve a redirect at ``path``; ``location`` is sent exactly as given, malformed or not."""
    if status not in REDIRECT_STATUSES:
        raise ValueError(f"{status} is not a redirect status; use one of {sorted(REDIRECT_STATUSES)}")
    routes.responses[path] = (status, [("Location", location)], b"")


def add_redirect_chain(
    routes: Routes, prefix: str, length: int, *, status: int = 302, final_body: bytes = b"done", loop: bool = False
) -> str:
    """Serve ``prefix/0 -> prefix/1 -> ... -> prefix/final`` with relative locations; returns the first path.

    With ``loop`` the last hop points back to the first and there is no final page.
    """
    if length < 1:
        raise ValueError("a redirect chain needs a length of at least 1")
    paths = [f"{prefix}/{index}" for index in range(length)]
    targets = [*paths[1:], paths[0] if loop else f"{prefix}/final"]
    for path, target in zip(paths, targets, strict=True):
        add_redirect(routes, path, target, status)
    if not loop:
        routes.responses[f"{prefix}/final"] = (200, [("Content-Type", "text/plain")], final_body)
    return paths[0]


@contextmanager
def plain_fixture_server(*, host: str = "127.0.0.1", port: int = 0) -> Iterator[FixtureServer]:
    """A plaintext HTTP fixture server, named so that tests say when they use plaintext."""
    with fixture_server(tls=None, host=host, port=port) as server:
        yield server


def legacy_tls_version(host: str, port: int) -> str | None:
    """The TLS version a fixture server negotiates with a client that permits every version, or None.

    This probes what a fixture actually serves, so a test of a legacy-version
    refusal can show that the server really offered the legacy version. It does
    not verify the server, and is never used for requests under test.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    context.set_ciphers("ALL:@SECLEVEL=0")
    try:
        with socket.create_connection((host, port), timeout=3) as raw, context.wrap_socket(raw) as secured:
            return secured.version()
    except OSError, ssl.SSLError:
        return None
