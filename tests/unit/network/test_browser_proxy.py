"""The per-worker browser egress proxy checks each tunnel's real scheme (RETRIEVAL-VALIDATION §5.5, gap G9).

Chromium sends ``CONNECT host:port`` for https, wss and ws alike, and plain
http as absolute-form requests. The proxy checks a TLS ClientHello as https
and a plaintext WebSocket upgrade as http, forwards one absolute-form request
per client connection, and caps the bytes it returns to its worker.

Each scenario runs in a private network namespace, because the policy admits
only public addresses for these destinations. The namespace's loopback
carries public-looking fixture addresses, so nothing leaves the host:

- ``allowed.test`` at 9.9.9.10, listed for https on 443;
- ``plain.test`` at 9.9.9.11, listed for plain http on 80;
- ``other.test`` at 9.9.9.12, listed for nothing.
"""

from __future__ import annotations

import logging
import os
import ssl
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import anyio
import pytest
from anyio.abc import SocketStream
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel
from outbound_fixtures import StaticResolver, fixture_server, plain_fixture_server

from grenslan.network.browser_proxy import BrowserEgressProxy
from grenslan.network.policy import NetworkPolicy

from tls_fixtures import TlsMaterial, make_tls_material
from websocket_fixtures import OP_TEXT, new_key, parse_frame, text_frame, upgrade_request, websocket_echo

pytestmark = pytest.mark.gate("R-G14")

ALLOWED, PLAIN, OTHER = "9.9.9.10", "9.9.9.11", "9.9.9.12"
ADDRESSES = [ALLOWED, PLAIN, OTHER]
WORKER = "worker-7"
# The PID namespace this test runs in, which its clients of the proxy share.
OWN_NAMESPACE = os.readlink("/proc/self/ns/pid")

POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [
            {"scheme": "https", "host": "allowed.test", "port": 443},
            {"scheme": "http", "host": "plain.test", "port": 80},
        ],
        "public_web": False,
        "allow_outbound_http": True,
    },
    retrieval=True,
)


class Lab:
    """A work directory, TLS material for ``allowed.test`` and the resolver the proxy uses."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.tls: TlsMaterial = make_tls_material(work, hostnames=("allowed.test",), ip_addresses=())
        self.resolver = StaticResolver({"allowed.test": [ALLOWED], "plain.test": [PLAIN], "other.test": [OTHER]})

    def server_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(self.tls.cert_file), str(self.tls.key_file))
        return context

    def proxy(self, *, namespace: str | None = OWN_NAMESPACE, **overrides: Any) -> BrowserEgressProxy:
        """A proxy that admits clients in PID namespace ``namespace``: by default this test's own, None for none."""
        settings: dict[str, Any] = {
            "connect_timeout": 3,
            "idle_timeout": 2,
            "max_tunnels": 4,
            "max_bytes": 1_000_000,
            "worker_id": WORKER,
        } | overrides
        proxy = BrowserEgressProxy(POLICY, resolver=self.resolver, **settings)
        if namespace is not None:
            proxy.admit_pid_namespace(namespace)
        return proxy

    @asynccontextmanager
    async def running(self, proxy: BrowserEgressProxy) -> AsyncIterator[Path]:
        path = self.work / f"browser-{len(list(self.work.glob('browser-*')))}.sock"
        async with anyio.create_task_group() as tasks:
            await tasks.start(proxy.serve, path)
            try:
                yield path
            finally:
                tasks.cancel_scope.cancel()


Scenario = Callable[[Lab], Awaitable[dict[str, Any]]]


def in_lab(scenario: Scenario) -> dict[str, Any]:
    """Run ``scenario(lab)`` in a private network namespace and return what it observed."""

    def body() -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="grenslan-browser-proxy-") as work:
            return anyio.run(scenario, Lab(Path(work)))

    return run_in_namespace(ADDRESSES, body)


async def read_head(stream: SocketStream) -> bytes:
    data = b""
    with anyio.fail_after(5):
        while b"\r\n\r\n" not in data:
            data += await stream.receive()
    return data


async def read_all(stream: SocketStream, *, seconds: float = 5) -> bytes:
    data = b""
    with anyio.fail_after(seconds):
        try:
            while True:
                data += await stream.receive()
        except (anyio.EndOfStream, anyio.BrokenResourceError):
            return data


async def connect(path: Path, authority: str) -> tuple[SocketStream, bytes]:
    """Send ``CONNECT authority`` and return the stream and the proxy's reply head."""
    stream = await anyio.connect_unix(path)
    await stream.send(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
    return stream, await read_head(stream)


async def tls_exchange(
    stream: SocketStream,
    context: ssl.SSLContext,
    hostname: str,
    request: bytes,
    *,
    byte_at_a_time: bool = False,
    prefix: bytes = b"",
) -> bytes:
    """Run TLS over ``stream``, send ``request`` and return the decrypted response.

    With ``byte_at_a_time`` the ClientHello is sent one byte per write. A
    ``prefix`` is sent in the same write as the ClientHello, before it.
    """
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = context.wrap_bio(incoming, outgoing, server_hostname=hostname)
    first = True

    async def flush() -> None:
        nonlocal first
        data = outgoing.read()
        if data and first and prefix:
            await stream.send(prefix + data)
        elif data and first and byte_at_a_time:
            for byte in data:
                await stream.send(bytes([byte]))
                await anyio.sleep(0.001)
        elif data:
            await stream.send(data)
        first = first and not data

    reply = bytearray()  # with a prefix, the proxy's answer to it, which precedes the TLS records

    async def fill() -> bool:
        try:
            data = await stream.receive()
        except (anyio.EndOfStream, anyio.BrokenResourceError):
            incoming.write_eof()
            return False
        if prefix and b"\r\n\r\n" not in reply:
            reply.extend(data)
            if b"\r\n\r\n" not in reply:
                return True
            head, _, data = bytes(reply).partition(b"\r\n\r\n")
            reply[:] = head + b"\r\n\r\n"
            if not head.startswith(b"HTTP/1.1 200"):
                raise AssertionError(f"the proxy answered {head!r}")
        incoming.write(data)
        return True

    with anyio.fail_after(10):
        while True:
            try:
                tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                await flush()
                await fill()
        await flush()
        tls.write(request)
        await flush()
        response = b""
        while True:
            try:
                chunk = tls.read(65536)
            except ssl.SSLWantReadError:
                if not await fill():
                    break
                continue
            except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
                break
            if not chunk:
                break
            response += chunk
    return response


async def websocket_round_trip(stream: SocketStream, host: str, message: str) -> tuple[bytes, str | None]:
    """Upgrade ``stream`` to a WebSocket and send ``message``: the reply head and the echoed text, if any."""
    await stream.send(upgrade_request(host, "/echo", key=new_key()))
    try:
        head = await read_head(stream)
    except (anyio.EndOfStream, anyio.BrokenResourceError):
        return b"", None
    await stream.send(text_frame(message))
    data = head.partition(b"\r\n\r\n")[2]
    with anyio.fail_after(5):
        while (parsed := parse_frame(data)) is None:
            data += await stream.receive()
    opcode, payload, _ = parsed
    return head, payload.decode() if opcode == OP_TEXT else None


GET_SECURE = b"GET /secure HTTP/1.1\r\nHost: allowed.test\r\nConnection: close\r\n\r\n"


async def _unlisted_connect(lab: Lab) -> dict[str, Any]:
    with sentinel((OTHER,), port=443) as other:
        async with lab.running(lab.proxy()) as path:
            stream, head = await connect(path, "other.test:443")
            await stream.aclose()
        other.assert_untouched()
        return {"head": head, "contacts": len(other.contacts), "lookups": lab.resolver.lookups}


def test_connect_to_an_unlisted_host_is_refused_before_any_connection() -> None:
    observed = in_lab(_unlisted_connect)
    assert observed["head"].startswith(b"HTTP/1.1 403")
    assert observed["contacts"] == 0
    assert observed["lookups"] == []


async def _tls_tunnel(lab: Lab) -> dict[str, Any]:
    with fixture_server(lab.tls, host=ALLOWED, port=443) as server:
        async with lab.running(lab.proxy()) as path:
            stream, head = await connect(path, "allowed.test:443")
            response = await tls_exchange(stream, lab.tls.client_context(), "allowed.test", GET_SECURE)
        return {"head": head, "response": response, "seen": [seen.path for seen in server.routes.seen]}


def test_tls_tunnel_to_an_https_destination_is_relayed() -> None:
    observed = in_lab(_tls_tunnel)
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["response"].startswith(b"HTTP/1.0 200")
    assert observed["response"].endswith(b"\r\n\r\nok")
    assert observed["seen"] == ["/secure"]


async def _websocket(lab: Lab) -> dict[str, Any]:
    with websocket_echo(PLAIN, 80, tls=None) as echo, sentinel((ALLOWED,), port=443) as https_only:
        async with lab.running(lab.proxy()) as path:
            stream, plain_head = await connect(path, "plain.test:80")
            plain_reply, plain_echo = await websocket_round_trip(stream, "plain.test", "hello")
            await stream.aclose()
            stream, https_head = await connect(path, "allowed.test:443")
            https_reply, https_echo = await websocket_round_trip(stream, "allowed.test:443", "hello")
            await stream.aclose()
        https_only.assert_untouched()
        return {
            "plain": (plain_head, plain_reply, plain_echo),
            "https_only": (https_head, https_reply, https_echo),
            "messages": list(echo.messages),
            "https_only_contacts": len(https_only.contacts),
        }


def test_websocket_upgrade_in_a_tunnel_is_checked_as_http() -> None:
    observed = in_lab(_websocket)
    head, reply, echoed = observed["plain"]
    assert head.startswith(b"HTTP/1.1 200")
    assert reply.startswith(b"HTTP/1.1 101")
    assert echoed == "hello"
    assert observed["messages"] == ["hello"]
    head, reply, echoed = observed["https_only"]
    assert head.startswith(b"HTTP/1.1 200")  # https is allowed, so the tunnel opens and the upgrade is read
    assert (reply, echoed) == (b"", None)  # then the upgrade, checked as http, is refused by closing
    assert observed["https_only_contacts"] == 0


UNRECOGNISED = {
    "binary": b"\x00\x01\x02\x03 not a protocol",
    "not-a-tls-record-version": b"\x16\x01\x00\x00\x10",
    "plain-request-without-upgrade": b"GET / HTTP/1.1\r\nHost: allowed.test\r\n\r\n",
    "other-method": b"POST / HTTP/1.1\r\nHost: allowed.test\r\nUpgrade: websocket\r\n\r\n",
}


async def _unrecognised(lab: Lab, payload: bytes) -> dict[str, Any]:
    with sentinel((ALLOWED,), port=443) as upstream:
        async with lab.running(lab.proxy(idle_timeout=5)) as path:
            stream, head = await connect(path, "allowed.test:443")
            await stream.send(payload)
            started = time.monotonic()
            rest = await read_all(stream)
            elapsed = time.monotonic() - started
        upstream.assert_untouched()
        return {"head": head, "rest": rest, "elapsed": elapsed, "contacts": len(upstream.contacts)}


@pytest.mark.parametrize("payload", UNRECOGNISED.values(), ids=UNRECOGNISED.keys())
def test_unrecognised_tunnel_bytes_are_refused(payload: bytes) -> None:
    observed = in_lab(lambda lab: _unrecognised(lab, payload))
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert observed["elapsed"] < 2  # closed on sight, not left to the idle timeout
    assert observed["contacts"] == 0


async def _fragmented(lab: Lab) -> dict[str, Any]:
    with fixture_server(lab.tls, host=ALLOWED, port=443) as server:
        async with lab.running(lab.proxy(idle_timeout=5)) as path:
            stream, head = await connect(path, "allowed.test:443")
            response = await tls_exchange(
                stream, lab.tls.client_context(), "allowed.test", GET_SECURE, byte_at_a_time=True
            )
        return {"head": head, "response": response, "seen": [seen.path for seen in server.routes.seen]}


def test_fragmented_client_hello_is_classified_as_https() -> None:
    observed = in_lab(_fragmented)
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["response"].endswith(b"\r\n\r\nok")
    assert observed["seen"] == ["/secure"]


async def _silent(lab: Lab) -> dict[str, Any]:
    with sentinel((ALLOWED,), port=443) as upstream, websocket_echo(PLAIN, 80, tls=None) as echo:
        async with lab.running(lab.proxy(idle_timeout=0.5, max_tunnels=1)) as path:
            stream, head = await connect(path, "allowed.test:443")
            started = time.monotonic()
            rest = await read_all(stream)
            elapsed = time.monotonic() - started
            await stream.aclose()
            stream, second_head = await connect(path, "plain.test:80")
            _, echoed = await websocket_round_trip(stream, "plain.test", "after")
            await stream.aclose()
        upstream.assert_untouched()
        return {
            "head": head,
            "rest": rest,
            "elapsed": elapsed,
            "contacts": len(upstream.contacts),
            "second_head": second_head,
            "echoed": echoed,
            "messages": list(echo.messages),
        }


def test_silent_tunnel_is_refused_without_an_upstream_connection() -> None:
    observed = in_lab(_silent)
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert 0.4 <= observed["elapsed"] < 2
    assert observed["contacts"] == 0
    assert observed["second_head"].startswith(b"HTTP/1.1 200")  # the only tunnel slot was freed
    assert observed["echoed"] == "after"
    assert observed["messages"] == ["after"]


async def _absolute_form(lab: Lab) -> dict[str, Any]:
    with plain_fixture_server(host=PLAIN, port=80) as server, sentinel((OTHER,), port=80) as other:
        async with lab.running(lab.proxy()) as path:
            stream = await anyio.connect_unix(path)
            await stream.send(
                b"GET http://plain.test/page?x=1 HTTP/1.1\r\nHost: plain.test\r\n"
                b"Connection: keep-alive\r\nProxy-Connection: keep-alive\r\nAccept: */*\r\n\r\n"
            )
            listed = await read_all(stream)
            stream = await anyio.connect_unix(path)
            await stream.send(b"GET http://other.test/ HTTP/1.1\r\nHost: other.test\r\n\r\n")
            unlisted = await read_all(stream)
        other.assert_untouched()
        return {
            "listed": listed,
            "unlisted": unlisted,
            "seen": [(seen.path, seen.headers) for seen in server.routes.seen],
            "other_contacts": len(other.contacts),
        }


def test_absolute_form_http_is_forwarded_only_to_listed_hosts() -> None:
    observed = in_lab(_absolute_form)
    assert observed["listed"].startswith(b"HTTP/1.0 200")
    assert observed["listed"].endswith(b"\r\n\r\nok")
    assert observed["unlisted"].startswith(b"HTTP/1.1 403")
    assert observed["other_contacts"] == 0
    [(path, headers)] = observed["seen"]
    assert path == "/page?x=1"  # origin form
    assert headers["connection"] == "close"
    assert headers["host"] == "plain.test"
    assert headers["accept"] == "*/*"
    assert "proxy-connection" not in headers


@asynccontextmanager
async def keep_alive_upstream(request_lines: list[str]) -> AsyncIterator[None]:
    """A plain HTTP upstream on plain.test:80 that answers every request and never closes first."""

    async def serve(connection: SocketStream) -> None:
        buffered = b""
        async with connection:
            try:
                while True:
                    while b"\r\n\r\n" not in buffered:
                        buffered += await connection.receive()
                    head, _, buffered = buffered.partition(b"\r\n\r\n")
                    request_lines.append(head.split(b"\r\n", 1)[0].decode())
                    await connection.send(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok")
            except (anyio.EndOfStream, anyio.BrokenResourceError):
                pass

    listener = await anyio.create_tcp_listener(local_host=PLAIN, local_port=80)
    async with anyio.create_task_group() as upstream:
        upstream.start_soon(listener.serve, serve)
        try:
            yield
        finally:
            await anyio.sleep(0.2)
            upstream.cancel_scope.cancel()


async def _keep_alive(lab: Lab) -> dict[str, Any]:
    request_lines: list[str] = []
    async with keep_alive_upstream(request_lines), lab.running(lab.proxy(idle_timeout=0.5)) as path:
        stream = await anyio.connect_unix(path)
        await stream.send(
            b"GET http://plain.test/first HTTP/1.1\r\nHost: plain.test\r\n\r\n"
            b"GET http://other.test/pipelined HTTP/1.1\r\nHost: other.test\r\n\r\n"
        )
        first = await read_head(stream)
        with suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
            await stream.send(b"GET http://other.test/after HTTP/1.1\r\nHost: other.test\r\n\r\n")
        rest = await read_all(stream)
    return {"response": first + rest, "request_lines": request_lines}


def test_a_second_request_on_one_connection_never_reaches_upstream() -> None:
    observed = in_lab(_keep_alive)
    assert observed["response"].startswith(b"HTTP/1.1 200")
    assert observed["response"].count(b"HTTP/1.1 200") == 1
    assert observed["request_lines"] == ["GET /first HTTP/1.1"]


BUDGET = 10_000


async def _budget(lab: Lab) -> dict[str, Any]:
    with plain_fixture_server(host=PLAIN, port=80) as server:
        server.routes.responses["/large"] = (200, [], b"x" * 50_000)
        proxy = lab.proxy(max_bytes=BUDGET)
        async with lab.running(proxy) as path:
            stream = await anyio.connect_unix(path)
            await stream.send(b"GET http://plain.test/large HTTP/1.1\r\nHost: plain.test\r\n\r\n")
            received = await read_all(stream)
            tunnel, later = await connect(path, "allowed.test:443")
            await tunnel.aclose()
        return {"received": len(received), "returned": proxy.bytes_returned, "later": later}


def test_byte_budget_closes_tunnels_and_refuses_later_requests() -> None:
    observed = in_lab(_budget)
    assert 0 < observed["received"] <= BUDGET
    assert observed["returned"] == observed["received"]
    assert observed["later"].startswith(b"HTTP/1.1 403")


async def _refusal_log(lab: Lab, caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    async with lab.running(lab.proxy()) as path:
        stream = await anyio.connect_unix(path)
        await stream.send(b"GET http://other.test/?secret=1 HTTP/1.1\r\nHost: other.test\r\n\r\n")
        response = await read_all(stream)
    messages = [record.getMessage() for record in caplog.records if record.name.startswith("grenslan.network")]
    return {"response": response, "messages": messages}


def test_refusal_log_names_worker_and_omits_query(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="grenslan.network")
    observed = in_lab(lambda lab: _refusal_log(lab, caplog))
    assert observed["response"].startswith(b"HTTP/1.1 403")
    [message] = observed["messages"]
    assert f"worker={WORKER}" in message
    assert "scheme=http" in message
    assert "host=other.test" in message
    assert "port=80" in message
    assert "secret" not in message


async def _absolute_form_refusal(lab: Lab, request: bytes) -> dict[str, Any]:
    with plain_fixture_server(host=PLAIN, port=80) as server, sentinel((OTHER,), port=80) as other:
        async with lab.running(lab.proxy()) as path:
            stream = await anyio.connect_unix(path)
            await stream.send(request)
            response = await read_all(stream)
        other.assert_untouched()
        return {
            "response": response,
            "seen": [seen.path for seen in server.routes.seen],
            "other_contacts": len(other.contacts),
            "lookups": lab.resolver.lookups,
        }


def assert_refused_untouched(observed: dict[str, Any], status: bytes) -> None:
    assert observed["response"].startswith(b"HTTP/1.1 " + status)
    assert observed["seen"] == []
    assert observed["other_contacts"] == 0


async def _connection_names_content_length(lab: Lab) -> dict[str, Any]:
    with plain_fixture_server(host=PLAIN, port=80) as server:
        async with lab.running(lab.proxy()) as path:
            stream = await anyio.connect_unix(path)
            await stream.send(
                b"POST http://plain.test/submit HTTP/1.1\r\nHost: plain.test\r\nConnection: content-length\r\n"
                + f"Content-Length: {len(SMUGGLED)}\r\n\r\n".encode()
                + SMUGGLED
            )
            response = await read_all(stream)
        return {"response": response, "seen": [(seen.path, seen.body) for seen in server.routes.seen]}


SMUGGLED = b"GET /smuggled HTTP/1.1\r\nHost: plain.test\r\n\r\n"


def test_connection_header_cannot_drop_content_length() -> None:
    observed = in_lab(_connection_names_content_length)
    assert observed["response"].startswith(b"HTTP/1.0 200")
    assert observed["seen"] == [("/submit", SMUGGLED)]  # one request; the body arrives as its body


def test_bare_line_feed_in_a_header_is_refused() -> None:
    request = (
        b"POST http://plain.test/ HTTP/1.1\r\nHost: plain.test\r\nX: a\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
    )
    assert_refused_untouched(in_lab(lambda lab: _absolute_form_refusal(lab, request)), b"400")


@pytest.mark.parametrize("name", [b"X(y)", b"X@y", b"X/y", b"X\x00y", b"X\x7fy"])
def test_header_name_that_is_not_a_token_is_refused(name: bytes) -> None:
    request = b"GET http://plain.test/ HTTP/1.1\r\nHost: plain.test\r\n" + name + b": 1\r\n\r\n"
    assert_refused_untouched(in_lab(lambda lab: _absolute_form_refusal(lab, request)), b"400")


@pytest.mark.parametrize("value", [b"a\x00b", b"a\rb", b"a\x01b"])
def test_control_character_in_a_header_value_is_refused(value: bytes) -> None:
    request = b"GET http://plain.test/ HTTP/1.1\r\nHost: plain.test\r\nX-Note: " + value + b"\r\n\r\n"
    assert_refused_untouched(in_lab(lambda lab: _absolute_form_refusal(lab, request)), b"400")


ABSOLUTE_FORM_REFUSALS = {
    "userinfo": (b"GET http://allowed@evil.test/ HTTP/1.1\r\nHost: evil.test\r\n\r\n", b"400"),
    "userinfo-on-a-listed-host": (b"GET http://plain.test@other.test/ HTTP/1.1\r\nHost: other.test\r\n\r\n", b"400"),
    "backslash": (b"GET http://plain.test\\@other.test/ HTTP/1.1\r\nHost: plain.test\r\n\r\n", b"400"),
    "transfer-encoding": (
        b"POST http://plain.test/ HTTP/1.1\r\nHost: plain.test\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        b"400",
    ),
    "conflicting-content-length": (
        b"POST http://plain.test/ HTTP/1.1\r\nHost: plain.test\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\n"
        b"abcdef",
        b"400",
    ),
    "unsupported-method": (b"TRACE http://plain.test/ HTTP/1.1\r\nHost: plain.test\r\n\r\n", b"405"),
    "unlisted-ipv6-literal": (b"GET http://[2001:db8::1]/ HTTP/1.1\r\nHost: [2001:db8::1]\r\n\r\n", b"403"),
    "https-target": (b"GET https://plain.test/ HTTP/1.1\r\nHost: plain.test\r\n\r\n", b"400"),
}  # fmt: skip


@pytest.mark.parametrize(
    ("request_bytes", "status"), ABSOLUTE_FORM_REFUSALS.values(), ids=ABSOLUTE_FORM_REFUSALS.keys()
)
def test_malformed_or_unlisted_absolute_form_requests_are_refused_untouched(
    request_bytes: bytes, status: bytes
) -> None:
    observed = in_lab(lambda lab: _absolute_form_refusal(lab, request_bytes))
    assert_refused_untouched(observed, status)
    assert observed["lookups"] == []


async def _stalled_body(lab: Lab) -> dict[str, Any]:
    with plain_fixture_server(host=PLAIN, port=80) as server:
        async with lab.running(lab.proxy(idle_timeout=0.5, max_tunnels=1)) as path:
            stream = await anyio.connect_unix(path)
            await stream.send(
                b"POST http://plain.test/stalled HTTP/1.1\r\nHost: plain.test\r\nContent-Length: 10\r\n\r\nabc"
            )
            stalled = await read_all(stream)
            stream = await anyio.connect_unix(path)
            await stream.send(b"GET http://plain.test/next HTTP/1.1\r\nHost: plain.test\r\n\r\n")
            following = await read_all(stream)
        return {"stalled": stalled, "following": following, "seen": [seen.path for seen in server.routes.seen]}


def test_a_stalled_request_body_is_timed_out_and_frees_its_slot() -> None:
    observed = in_lab(_stalled_body)
    assert observed["stalled"].startswith(b"HTTP/1.1 408")
    assert observed["following"].startswith(b"HTTP/1.0 200")
    assert "/next" in observed["seen"]


async def _upgrade_refused(lab: Lab, request: bytes) -> dict[str, Any]:
    with websocket_echo(PLAIN, 80, tls=None) as echo:
        async with lab.running(lab.proxy(idle_timeout=5)) as path:
            stream, head = await connect(path, "plain.test:80")
            await stream.send(request)
            started = time.monotonic()
            rest = await read_all(stream)
            elapsed = time.monotonic() - started
        return {"head": head, "rest": rest, "elapsed": elapsed, "connections": echo.connections}


def upgrade(target: str, *host_lines: str) -> bytes:
    headers = "".join(f"{line}\r\n" for line in host_lines)
    return (
        f"GET {target} HTTP/1.1\r\n{headers}Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {new_key()}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode()


OTHER_HOSTS = {
    "another-host": upgrade("/echo", "Host: other.test"),
    "another-port": upgrade("/echo", "Host: plain.test:8080"),
    "no-host": upgrade("/echo"),
    "two-hosts": upgrade("/echo", "Host: plain.test", "Host: other.test"),
    "absolute-target-elsewhere": upgrade("ws://other.test/echo", "Host: plain.test"),
    "absolute-target-with-userinfo": upgrade("ws://plain.test@other.test/echo", "Host: plain.test"),
}


@pytest.mark.parametrize("request_bytes", OTHER_HOSTS.values(), ids=OTHER_HOSTS.keys())
def test_websocket_upgrade_with_another_host_is_refused(request_bytes: bytes) -> None:
    observed = in_lab(lambda lab: _upgrade_refused(lab, request_bytes))
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert observed["elapsed"] < 2
    assert observed["connections"] == 0


SAME_HOST = {
    "default-port": upgrade("/echo", "Host: plain.test"),
    "explicit-port-any-case": upgrade("/echo", "Host: Plain.TEST:80"),
    "absolute-target": upgrade("ws://plain.test/echo", "Host: plain.test:80"),
}


async def _upgrade_accepted(lab: Lab, request: bytes) -> dict[str, Any]:
    with websocket_echo(PLAIN, 80, tls=None) as echo:
        async with lab.running(lab.proxy()) as path:
            stream, _ = await connect(path, "plain.test:80")
            await stream.send(request)
            reply = await read_head(stream)
            await stream.aclose()
        return {"reply": reply, "connections": echo.connections}


@pytest.mark.parametrize("request_bytes", SAME_HOST.values(), ids=SAME_HOST.keys())
def test_websocket_upgrade_naming_the_tunnel_authority_is_admitted(request_bytes: bytes) -> None:
    observed = in_lab(lambda lab: _upgrade_accepted(lab, request_bytes))
    assert observed["reply"].startswith(b"HTTP/1.1 101")
    assert observed["connections"] == 1


def test_bytes_after_the_upgrade_request_are_refused() -> None:
    request = upgrade_request("plain.test", "/echo", key=new_key()) + text_frame("early")
    observed = in_lab(lambda lab: _upgrade_refused(lab, request))
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert observed["connections"] == 0


async def _declined(lab: Lab) -> dict[str, Any]:
    request_lines: list[str] = []
    async with keep_alive_upstream(request_lines), lab.running(lab.proxy(idle_timeout=2)) as path:
        stream, _ = await connect(path, "plain.test:80")
        await stream.send(upgrade_request("plain.test", "/echo", key=new_key()))
        response = await read_head(stream)
        with suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
            await stream.send(b"GET /second HTTP/1.1\r\nHost: plain.test\r\n\r\n")
        started = time.monotonic()
        response += await read_all(stream)
        elapsed = time.monotonic() - started
    return {"response": response, "elapsed": elapsed, "request_lines": request_lines}


def test_declined_upgrade_closes_the_tunnel() -> None:
    observed = in_lab(_declined)
    head, _, body = observed["response"].partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200")
    assert b"\r\nConnection: close" in head
    assert b"keep-alive" not in head.lower()
    assert body == b"ok"
    assert observed["elapsed"] < 1  # closed once the response ends, not at the idle timeout
    assert observed["request_lines"] == ["GET /echo HTTP/1.1"]


async def _declined_huge(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    sent = 0

    async def streaming(connection: SocketStream) -> None:
        nonlocal sent
        async with connection:
            head = b""
            with suppress(anyio.EndOfStream, anyio.BrokenResourceError, anyio.ClosedResourceError):
                while b"\r\n\r\n" not in head:
                    head += await connection.receive()
                await connection.send(b"HTTP/1.1 200 OK\r\nContent-Length: 10000000000\r\n\r\n")
                await anyio.sleep(0.2)  # the body arrives apart from the head
                while sent < 4_000_000:
                    await connection.send(b"x" * 65536)
                    sent += 65536
                await anyio.sleep(10)

    proxy = lab.proxy(idle_timeout=3, max_bytes=1000)
    delivered: list[int] = []
    deliver = proxy._deliver

    async def recording(client: SocketStream, chunk: bytes) -> bool:
        delivered.append(len(chunk))
        return await deliver(client, chunk)

    monkeypatch.setattr(proxy, "_deliver", recording)
    listener = await anyio.create_tcp_listener(local_host=PLAIN, local_port=80)
    async with anyio.create_task_group() as upstream:
        upstream.start_soon(listener.serve, streaming)
        async with lab.running(proxy) as path:
            stream, _ = await connect(path, "plain.test:80")
            request = upgrade_request("plain.test", "/echo", key=new_key())
            await stream.send(request)
            started = time.monotonic()
            received = await read_all(stream)
            elapsed = time.monotonic() - started
        upstream.cancel_scope.cancel()
    return {
        "received": received,
        "elapsed": elapsed,
        "delivered": delivered,
        "returned": proxy.bytes_returned,
        "sent": proxy.bytes_sent,
        "request": request,
        "streamed": sent,
    }


def test_declined_upgrade_body_is_streamed_within_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    observed = in_lab(lambda lab: _declined_huge(lab, monkeypatch))
    assert observed["received"].startswith(b"HTTP/1.1 200")
    # The upgrade request sent upstream and the body streamed back share the budget until it is spent.
    assert observed["sent"] == len(observed["request"])
    assert len(observed["received"]) == 1000 - observed["sent"]
    assert observed["returned"] == len(observed["received"])
    assert observed["elapsed"] < 1.5  # closed when the budget ran out, not at the idle timeout
    assert max(observed["delivered"]) <= 65536  # never more than one read chunk held at a time


async def _outside_peer(lab: Lab, caplog: pytest.LogCaptureFixture, namespace: str | None) -> dict[str, Any]:
    with sentinel((ALLOWED,), port=443) as upstream:
        async with lab.running(lab.proxy(namespace=namespace)) as path:
            stream = await anyio.connect_unix(path)
            await stream.send(b"CONNECT allowed.test:443 HTTP/1.1\r\nHost: allowed.test:443\r\n\r\n")
            reply = await read_all(stream)
        upstream.assert_untouched()
    messages = [record.getMessage() for record in caplog.records if record.name.startswith("grenslan.network")]
    return {
        "reply": reply,
        "contacts": len(upstream.contacts),
        "lookups": lab.resolver.lookups,
        "messages": messages,
        "pid": os.getpid(),
    }


@pytest.mark.gate("R-G15")  # no process outside the worker uses its egress
@pytest.mark.parametrize("namespace", [None, "pid:[1]"], ids=["no-namespace-yet", "another-namespace"])
def test_a_client_outside_the_worker_s_pid_namespace_is_refused_without_contact(
    caplog: pytest.LogCaptureFixture, namespace: str | None
) -> None:
    caplog.set_level(logging.WARNING, logger="grenslan.network")
    observed = in_lab(lambda lab: _outside_peer(lab, caplog, namespace))
    assert observed["reply"] == b""  # closed without any answer, so never a 200
    assert observed["contacts"] == 0
    assert observed["lookups"] == []
    [message] = observed["messages"]
    assert f"worker={WORKER}" in message
    assert f"peer_pid={observed['pid']}" in message
    assert "PID namespace" in message


@asynccontextmanager
async def sink(host: str, port: int, received: list[int]) -> AsyncIterator[None]:
    """A TCP upstream that reads and counts everything it is sent and never answers."""

    async def serve(connection: SocketStream) -> None:
        async with connection:
            with suppress(anyio.EndOfStream, anyio.BrokenResourceError, anyio.ClosedResourceError):
                while True:
                    received[0] += len(await connection.receive())

    listener = await anyio.create_tcp_listener(local_host=host, local_port=port)
    async with anyio.create_task_group() as upstream:
        upstream.start_soon(listener.serve, serve)
        try:
            yield
        finally:
            await anyio.sleep(0.2)
            upstream.cancel_scope.cancel()


UPLOAD_BUDGET = 20_000


async def _upload(lab: Lab, caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    received = [0]
    proxy = lab.proxy(max_bytes=UPLOAD_BUDGET, idle_timeout=5)
    async with sink(ALLOWED, 443, received), lab.running(proxy) as path:
        stream, head = await connect(path, "allowed.test:443")
        started = time.monotonic()
        with suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
            # A TLS record header, then far more than the budget, in several writes.
            await stream.send(b"\x16\x03\x01")
            for _ in range(10):
                await stream.send(b"u" * 10_000)
                await anyio.sleep(0.01)
        rest = await read_all(stream)
        elapsed = time.monotonic() - started
    messages = [record.getMessage() for record in caplog.records if record.name.startswith("grenslan.network")]
    return {
        "head": head,
        "rest": rest,
        "elapsed": elapsed,
        "received": received[0],
        "sent": proxy.bytes_sent,
        "messages": messages,
    }


def test_an_upload_beyond_the_byte_budget_is_cut_off_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="grenslan.network")
    observed = in_lab(lambda lab: _upload(lab, caplog))
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert 0 < observed["received"] <= UPLOAD_BUDGET
    assert observed["sent"] == observed["received"]
    assert observed["elapsed"] < 4  # closed when the budget ran out, not at the idle timeout
    assert any(
        "byte budget is exhausted" in message and "host=allowed.test" in message for message in observed["messages"]
    )


async def _large_body(lab: Lab, caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    with plain_fixture_server(host=PLAIN, port=80) as server:
        proxy = lab.proxy(max_bytes=UPLOAD_BUDGET)
        async with lab.running(proxy) as path:
            stream = await anyio.connect_unix(path)
            body = b"b" * (UPLOAD_BUDGET * 2)
            with suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
                await stream.send(
                    b"POST http://plain.test/upload HTTP/1.1\r\nHost: plain.test\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode()
                    + body
                )
            response = await read_all(stream)
        messages = [record.getMessage() for record in caplog.records if record.name.startswith("grenslan.network")]
        return {
            "response": response,
            "seen": [seen.path for seen in server.routes.seen],
            "sent": proxy.bytes_sent,
            "messages": messages,
        }


def test_a_plain_http_request_body_beyond_the_byte_budget_is_refused(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="grenslan.network")
    observed = in_lab(lambda lab: _large_body(lab, caplog))
    assert observed["response"].startswith(b"HTTP/1.1 403")
    assert observed["seen"] == []
    assert observed["sent"] == 0
    assert any(
        "byte budget is exhausted" in message and "host=plain.test" in message for message in observed["messages"]
    )


async def _spent_before_connect(lab: Lab) -> dict[str, Any]:
    received = [0]
    proxy = lab.proxy(max_bytes=UPLOAD_BUDGET, idle_timeout=5)
    async with sink(ALLOWED, 443, received), lab.running(proxy) as path:
        first, _ = await connect(path, "allowed.test:443")
        second, second_head = await connect(path, "allowed.test:443")
        # The first tunnel spends the whole budget after the second was admitted.
        with suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
            await first.send(b"\x16\x03\x01" + b"u" * (UPLOAD_BUDGET * 2))
        await read_all(first)
        connections_before = received[0]
        with suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
            await second.send(b"\x16\x03\x01hello")
        rest = await read_all(second)
    return {"second_head": second_head, "rest": rest, "before": connections_before, "after": received[0]}


def test_a_tunnel_admitted_before_the_budget_ran_out_opens_no_upstream_connection() -> None:
    observed = in_lab(_spent_before_connect)
    assert observed["second_head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert observed["after"] == observed["before"]  # nothing of the second tunnel reached upstream


async def _split_upgrade(lab: Lab) -> dict[str, Any]:
    with websocket_echo(PLAIN, 80, tls=None) as echo:
        async with lab.running(lab.proxy(idle_timeout=5)) as path:
            stream, head = await connect(path, "plain.test:80")
            request = upgrade_request("plain.test", "/echo", key=new_key())
            for piece in (request[:3], request[3:20], request[20:-2], request[-2:]):
                await stream.send(piece)
                await anyio.sleep(0.05)
            reply = await read_head(stream)
            await stream.send(text_frame("split"))
            data = reply.partition(b"\r\n\r\n")[2]
            with anyio.fail_after(5):
                while (parsed := parse_frame(data)) is None:
                    data += await stream.receive()
            await stream.aclose()
        return {"head": head, "reply": reply, "echoed": parsed[1].decode(), "connections": echo.connections}


def test_websocket_upgrade_split_across_writes_is_classified_once() -> None:
    observed = in_lab(_split_upgrade)
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["reply"].startswith(b"HTTP/1.1 101")
    assert observed["echoed"] == "split"
    assert observed["connections"] == 1


async def _dribble(lab: Lab) -> dict[str, Any]:
    with websocket_echo(PLAIN, 80, tls=None) as echo:
        async with lab.running(lab.proxy(idle_timeout=1)) as path:
            stream, head = await connect(path, "plain.test:80")
            started = time.monotonic()
            closed_after: float | None = None
            request = upgrade_request("plain.test", "/echo", key=new_key())
            try:
                # Each byte arrives well within the idle timeout, but the head never completes.
                for byte in request[:-4]:
                    await stream.send(bytes([byte]))
                    await anyio.sleep(0.05)
                    if time.monotonic() - started > 4:
                        break
                rest = await read_all(stream)
            except (anyio.BrokenResourceError, anyio.ClosedResourceError):
                rest = b""
            closed_after = time.monotonic() - started
        return {"head": head, "rest": rest, "closed_after": closed_after, "connections": echo.connections}


def test_a_dribbling_client_is_refused_within_the_idle_timeout_without_upstream() -> None:
    observed = in_lab(_dribble)
    assert observed["head"].startswith(b"HTTP/1.1 200")
    assert observed["rest"] == b""
    assert observed["closed_after"] < 2.5  # the classification deadline is not reset by each byte
    assert observed["connections"] == 0


async def _connect_with_first_bytes(lab: Lab) -> dict[str, Any]:
    with fixture_server(lab.tls, host=ALLOWED, port=443) as server, websocket_echo(PLAIN, 80, tls=None) as echo:
        async with lab.running(lab.proxy()) as path:
            stream = await anyio.connect_unix(path)
            connect_head = b"CONNECT allowed.test:443 HTTP/1.1\r\nHost: allowed.test:443\r\n\r\n"
            raw = await tls_exchange(stream, lab.tls.client_context(), "allowed.test", GET_SECURE, prefix=connect_head)
            stream = await anyio.connect_unix(path)
            await stream.send(
                b"CONNECT plain.test:80 HTTP/1.1\r\nHost: plain.test:80\r\n\r\n"
                + upgrade_request("plain.test", "/echo", key=new_key())
            )
            upgrade_reply = await read_head(stream)
            if b"HTTP/1.1 101" not in upgrade_reply:
                upgrade_reply += await read_head(stream)
            await stream.aclose()
        return {
            "tls": raw,
            "seen": [seen.path for seen in server.routes.seen],
            "upgrade": upgrade_reply,
            "connections": echo.connections,
        }


def test_connect_head_and_first_tunnel_bytes_in_one_write_are_both_handled() -> None:
    observed = in_lab(_connect_with_first_bytes)
    assert observed["tls"].endswith(b"\r\n\r\nok")
    assert observed["seen"] == ["/secure"]
    assert observed["upgrade"].startswith(b"HTTP/1.1 200 Connection established\r\n\r\nHTTP/1.1 101")
    assert observed["connections"] == 1
