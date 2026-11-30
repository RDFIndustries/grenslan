"""Streaming a response body through a sink: decoding, limits, completeness and provenance.

``OutboundClient.stream_to`` hands the final response head and its decoded
body chunks to a sink, so a body is never held whole in memory. Encoded bytes
are bounded by ``max_bytes`` and charged to the budget; decoded bytes are
bounded by ``max_decoded_bytes`` and, past 1 MiB, by an optional ratio. A
declared ``Content-Length`` that is not met is incomplete; a body without one,
ended by the connection closing, is complete.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import random
import resource
import socket
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import anyio
import pytest
from boundary_fixtures import destination, policy
from network_fixtures import sentinel
from outbound_fixtures import Routes, StaticResolver, add_redirect, plain_fixture_server

from grenslan.network.backend import PolicyBackend, system_resolver
from grenslan.network.client import Credential, OutboundClient, OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.network.stream import Decoder, ResponseHead
from grenslan.service.execution import LEDGER, InvocationBudget

LOOPBACK = {"origin.test": ["127.0.0.1"]}
MIB = 1024 * 1024


def _policy(port: int) -> NetworkPolicy:
    return policy(destination("origin.test", port, "http", private=True), allow_outbound_http=True)


def _client(port: int) -> OutboundClient:
    return OutboundClient(_policy(port), resolver=StaticResolver(LOOPBACK))


class Collected:
    def __init__(self) -> None:
        self.head: ResponseHead | None = None
        self.body = bytearray()


async def collect(head: ResponseHead, chunks: AsyncIterator[bytes]) -> Collected:
    collected = Collected()
    collected.head = head
    async for chunk in chunks:
        collected.body.extend(chunk)
    return collected


async def ignore(head: ResponseHead, chunks: AsyncIterator[bytes]) -> int:
    return head.status


async def _stream(port: int, path: str, **options: object) -> object:
    settings: dict[str, object] = {"timeout": 10.0, "max_bytes": 64 * MIB, "max_decoded_bytes": 64 * MIB}
    settings.update(options)
    sink = settings.pop("sink", collect)
    async with _client(port) as client:
        return await client.stream_to("GET", f"http://origin.test:{port}{path}", sink, **settings)  # type: ignore[arg-type]


def _serve(routes: Routes, path: str, body: bytes, *headers: tuple[str, str], status: int = 200) -> None:
    routes.responses[path] = (status, list(headers), body)


def _noise(seed: int, size: int) -> bytes:
    """Reproducible incompressible fixture bytes."""
    return random.Random(seed).randbytes(size)  # noqa: S311 - fixture content, not a secret


def _raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


def _mixed(random_bytes: int, total: int) -> bytes:
    """Incompressible bytes followed by zeros: about ``total / random_bytes`` times compressible."""
    return _noise(0, random_bytes) + bytes(total - random_bytes)


def _kind(error: pytest.ExceptionInfo[OutboundError]) -> str:
    return error.value.kind


async def test_body_hash_and_head_match_the_fixture() -> None:
    body = _noise(1, 300_000)
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/final", body, ("Content-Type", "application/pdf"))
        add_redirect(origin.routes, "/start", "/final")
        result = await _stream(origin.port, "/start")
    collected = result.value  # type: ignore[attr-defined]
    head = result.head  # type: ignore[attr-defined]
    assert hashlib.sha256(collected.body).digest() == hashlib.sha256(body).digest()
    assert head.status == 200
    assert head.url == f"http://origin.test:{origin.port}/final"
    assert head.redirects == (f"http://origin.test:{origin.port}/start",)
    assert head.header("content-type") == "application/pdf"
    assert head.observed_at.endswith("Z")
    observed = datetime.fromisoformat(head.observed_at)
    assert observed.tzinfo is not None
    assert abs((datetime.now(UTC) - observed).total_seconds()) < 30
    assert result.content_encoding is None  # type: ignore[attr-defined]
    assert result.encoded_bytes == result.decoded_bytes == len(body)  # type: ignore[attr-defined]
    assert origin.routes.seen[-1].headers["accept-encoding"] == "gzip, deflate"


@pytest.mark.parametrize(
    ("encoding", "encode"),
    [("gzip", gzip.compress), ("deflate", zlib.compress), ("deflate", _raw_deflate)],
    ids=["gzip", "deflate-zlib", "deflate-raw"],
)
async def test_gzip_and_deflate_are_decoded(encoding: str, encode: object) -> None:
    body = b"grenslan " * 50_000
    encoded = encode(body)  # type: ignore[operator]
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/z", encoded, ("Content-Encoding", encoding))
        result = await _stream(origin.port, "/z")
    assert bytes(result.value.body) == body  # type: ignore[attr-defined]
    assert result.content_encoding == encoding  # type: ignore[attr-defined]
    assert result.encoding_requested is True  # type: ignore[attr-defined]
    assert result.encoded_bytes == len(encoded)  # type: ignore[attr-defined]
    assert result.decoded_bytes == len(body)  # type: ignore[attr-defined]


async def test_unrequested_encoding_is_decoded_and_recorded() -> None:
    body = b"plain words " * 10_000
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/z", gzip.compress(body), ("Content-Encoding", "gzip"))
        result = await _stream(origin.port, "/z", decode=False)
    assert origin.routes.seen[-1].headers["accept-encoding"] == "identity"
    assert bytes(result.value.body) == body  # type: ignore[attr-defined]
    assert result.content_encoding == "gzip"  # type: ignore[attr-defined]
    assert result.encoding_requested is False  # type: ignore[attr-defined]


async def test_encoding_spelling() -> None:
    body = b"spelling " * 1000
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/upper", gzip.compress(body), ("Content-Encoding", "GZIP"))
        _serve(origin.routes, "/identity", body, ("Content-Encoding", "identity"))
        _serve(origin.routes, "/stacked", gzip.compress(gzip.compress(body)), ("Content-Encoding", "gzip, gzip"))
        _serve(origin.routes, "/br", b"\x0b\x02\x80", ("Content-Encoding", "br"))
        upper = await _stream(origin.port, "/upper")
        identity = await _stream(origin.port, "/identity")
        for path in ("/stacked", "/br"):
            with pytest.raises(OutboundError) as error:
                await _stream(origin.port, path)
            assert _kind(error) == "encoding", path
    assert bytes(upper.value.body) == body  # type: ignore[attr-defined]
    assert upper.content_encoding == "gzip"  # type: ignore[attr-defined]
    assert bytes(identity.value.body) == body  # type: ignore[attr-defined]
    assert identity.content_encoding is None  # type: ignore[attr-defined]


async def test_invalid_gzip_raises_encoding() -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/bad", b"\x1f\x8b\x08\x00not really gzip at all", ("Content-Encoding", "gzip"))
        _serve(origin.routes, "/cut", gzip.compress(b"x" * 100_000)[:-12], ("Content-Encoding", "gzip"))
        for path in ("/bad", "/cut"):
            with pytest.raises(OutboundError) as error:
                await _stream(origin.port, path)
            assert _kind(error) == "encoding", path


async def test_download_cap_raises_too_large() -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/big", bytes(200_000))
        origin.routes.unsized.add("/unsized")
        _serve(origin.routes, "/unsized", bytes(200_000))
        for path in ("/big", "/unsized"):
            with pytest.raises(OutboundError) as error:
                await _stream(origin.port, path, max_bytes=100_000)
            assert _kind(error) == "too_large", path


async def test_gzip_bomb_raises_expansion() -> None:
    bomb = gzip.compress(bytes(64 * MIB), compresslevel=9)
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/bomb", bomb, ("Content-Encoding", "gzip"))
        with pytest.raises(OutboundError) as error:
            await _stream(origin.port, "/bomb", max_decoded_bytes=4 * MIB)
    assert _kind(error) == "expansion"


async def test_ratio_cap_only_after_one_mib() -> None:
    small = _mixed(9 * 1024, 900 * 1024)
    large = _mixed(20 * 1024, 2 * MIB)
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/small", gzip.compress(small), ("Content-Encoding", "gzip"))
        _serve(origin.routes, "/large", gzip.compress(large), ("Content-Encoding", "gzip"))
        passed = await _stream(origin.port, "/small", max_ratio=10.0)
        with pytest.raises(OutboundError) as error:
            await _stream(origin.port, "/large", max_ratio=10.0)
    assert len(passed.value.body) == len(small)  # type: ignore[attr-defined]
    assert _kind(error) == "expansion"


async def test_truncated_body_raises_incomplete() -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/cut", bytes(100_000))
        origin.routes.truncated.add("/cut")
        with pytest.raises(OutboundError) as error:
            await _stream(origin.port, "/cut")
    assert _kind(error) == "incomplete"


async def test_gzip_content_length_counts_encoded_bytes() -> None:
    body = b"counted " * 100_000
    encoded = gzip.compress(body)
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/z", encoded, ("Content-Encoding", "gzip"))
        result = await _stream(origin.port, "/z")
    assert result.head.header("content-length") == str(len(encoded))  # type: ignore[attr-defined]
    assert result.encoded_bytes == len(encoded)  # type: ignore[attr-defined]
    assert result.decoded_bytes == len(body)  # type: ignore[attr-defined]
    assert bytes(result.value.body) == body  # type: ignore[attr-defined]


async def test_unsized_body_ended_by_close_is_complete() -> None:
    body = _noise(2, 150_000)
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/open", body)
        origin.routes.unsized.add("/open")
        result = await _stream(origin.port, "/open")
    assert bytes(result.value.body) == body  # type: ignore[attr-defined]


async def test_slow_body_raises_timeout() -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/slow", bytes(200))
        origin.routes.slow["/slow"] = (0.0, 0.05)
        with pytest.raises(OutboundError) as error:
            await _stream(origin.port, "/slow", timeout=1.0)
    assert _kind(error) == "timeout"
    assert error.value.head is not None
    assert error.value.head.status == 200


async def test_cancellation_mid_body_propagates() -> None:
    received: list[int] = []

    async def counting(head: ResponseHead, chunks: AsyncIterator[bytes]) -> None:
        async for chunk in chunks:
            received.append(len(chunk))

    with plain_fixture_server() as origin:
        _serve(origin.routes, "/slow", bytes(200))
        origin.routes.slow["/slow"] = (0.0, 0.05)
        with anyio.move_on_after(0.5) as scope:
            await _stream(origin.port, "/slow", sink=counting)
    assert scope.cancelled_caught
    assert 0 < sum(received) < 200


async def test_error_after_head_carries_the_head() -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/cut", bytes(100_000), ("ETag", '"v1"'))
        origin.routes.truncated.add("/cut")
        with pytest.raises(OutboundError) as error:
            await _stream(origin.port, "/cut")
    head = error.value.head
    assert head is not None
    assert head.status == 200
    assert head.header("etag") == '"v1"'


async def test_error_before_head_carries_no_head() -> None:
    with plain_fixture_server() as origin:
        port = origin.port
    with pytest.raises(OutboundError) as error:
        await _stream(port, "/gone")
    assert _kind(error) == "connect"
    assert error.value.head is None


async def test_budget_is_charged_per_encoded_chunk() -> None:
    body = b"budgeted " * 50_000
    encoded = gzip.compress(body)
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=len(encoded) + 1000, output_bytes=1)
    handle = LEDGER.open(budget)
    try:
        with plain_fixture_server() as origin:
            _serve(origin.routes, "/z", encoded, ("Content-Encoding", "gzip"))
            _serve(origin.routes, "/more", bytes(5000))
            await _stream(origin.port, "/z", budget_handle=handle)
            assert budget.remaining_download == 1000
            with pytest.raises(OutboundError) as error:
                await _stream(origin.port, "/more", budget_handle=handle)
        assert _kind(error) == "budget"
    finally:
        LEDGER.close(handle)


async def test_sink_that_does_not_read_stops_the_transfer() -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/huge", bytes(64 * MIB))
        result = await _stream(origin.port, "/huge", sink=ignore, max_bytes=128 * MIB, max_decoded_bytes=128 * MIB)
        deadline = time.monotonic() + 5
        while not origin.routes.closed and time.monotonic() < deadline:
            time.sleep(0.05)
    assert result.value == 200  # type: ignore[attr-defined]
    assert origin.routes.closed == ["/huge"]
    assert result.encoded_bytes < 64 * MIB  # type: ignore[attr-defined]


async def test_caller_may_not_choose_the_accept_encoding() -> None:
    with plain_fixture_server() as origin, pytest.raises(ValueError, match="Accept-Encoding"):
        await _stream(origin.port, "/", headers=[("Accept-Encoding", "br")])


def test_backend_hook_requires_a_policy_backend() -> None:
    scope = _policy(80)
    with pytest.raises(TypeError):
        OutboundClient(scope, backend=object(), resolver=system_resolver)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="policy"):
        OutboundClient(scope, backend=PolicyBackend(_policy(81), system_resolver), resolver=system_resolver)
    OutboundClient(scope, backend=PolicyBackend(scope, system_resolver), resolver=system_resolver)


async def test_environment_proxy_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    with sentinel(("127.0.0.1",)) as watch, plain_fixture_server() as origin:
        address, port = watch.endpoint("127.0.0.1")
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, f"http://{address}:{port}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        result = await _stream(origin.port, "/")
        assert bytes(result.value.body) == b"ok"  # type: ignore[attr-defined]
        assert len(origin.routes.seen) == 1
        watch.assert_untouched()


@contextmanager
def _generated_origin(size: int) -> Iterator[int]:
    """One response of ``size`` generated bytes, so the server holds no body in memory."""
    listener = socket.create_server(("127.0.0.1", 0))
    block = bytes(range(256)) * 256

    def serve() -> None:
        connection, _ = listener.accept()
        with connection:
            data = b""
            while b"\r\n\r\n" not in data:
                data += connection.recv(4096)
            connection.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\nConnection: close\r\n\r\n".encode())
            remaining = size
            while remaining:
                piece = block[: min(len(block), remaining)]
                connection.sendall(piece)
                remaining -= len(piece)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        thread.join(timeout=30)
        listener.close()


@pytest.mark.slow
async def test_streams_200_mib_with_flat_memory() -> None:
    size = 200 * MIB
    block = bytes(range(256)) * 256
    expected = hashlib.sha256()
    for _ in range(size // len(block)):
        expected.update(block)

    async def hashing(head: ResponseHead, chunks: AsyncIterator[bytes]) -> str:
        digest = hashlib.sha256()
        async for chunk in chunks:
            digest.update(chunk)
        return digest.hexdigest()

    with _generated_origin(size) as port:
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        result = await _stream(port, "/", sink=hashing, max_bytes=size, max_decoded_bytes=size, timeout=120.0)
        growth_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
    assert result.value == expected.hexdigest()  # type: ignore[attr-defined]
    assert result.encoded_bytes == size  # type: ignore[attr-defined]
    assert growth_kib < 16 * 1024


async def test_transport_tracing_never_logs_headers(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/?q=QUERYVALUE", b"ok", ("Set-Cookie", "session=C00KIEVALUE"))
        credential = Credential(f"http://origin.test:{origin.port}", [("Authorization", "Bearer T0KENVALUE")])
        async with _client(origin.port) as client:
            await client.request(
                "GET", f"http://origin.test:{origin.port}/?q=QUERYVALUE", timeout=5, credential=credential
            )
            await _stream(origin.port, "/?q=QUERYVALUE")
    for secret in ("T0KENVALUE", "C00KIEVALUE", "QUERYVALUE"):
        assert secret not in caplog.text


async def test_every_gzip_member_is_decoded() -> None:
    with plain_fixture_server() as origin:
        _serve(
            origin.routes, "/members", gzip.compress(b"part1 ") + gzip.compress(b"part2"), ("Content-Encoding", "gzip")
        )
        result = await _stream(origin.port, "/members")
    assert bytes(result.value.body) == b"part1 part2"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("coding", "body"),
    [
        ("gzip", gzip.compress(b"complete") + b"trailing junk"),
        ("deflate", zlib.compress(b"complete") + b"trailing junk"),
        ("deflate", zlib.compress(b"one") + zlib.compress(b"two")),
    ],
    ids=["gzip-junk", "deflate-junk", "deflate-two-streams"],
)
async def test_data_after_the_encoded_stream_is_refused(coding: str, body: bytes) -> None:
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/z", body, ("Content-Encoding", coding))
        with pytest.raises(OutboundError) as error:
            await _stream(origin.port, "/z")
    assert _kind(error) == "encoding"


async def test_repeated_content_encoding_lines_are_one_list() -> None:
    body = gzip.compress(gzip.compress(b"twice"))
    with plain_fixture_server() as origin:
        _serve(origin.routes, "/twice", body, ("Content-Encoding", "gzip"), ("Content-Encoding", "gzip"))
        _serve(origin.routes, "/br", gzip.compress(b"x"), ("Content-Encoding", "gzip"), ("Content-Encoding", "br"))
        for path in ("/twice", "/br"):
            with pytest.raises(OutboundError) as error:
                await _stream(origin.port, path)
            assert _kind(error) == "encoding", path


@pytest.mark.parametrize("first", [0, 1, 2], ids=["whole", "one-byte-first", "two-byte-first"])
def test_wrapped_deflate_split_anywhere_is_decoded(first: int) -> None:
    body = zlib.compress(b"wrapped deflate body" * 50)
    decoder = Decoder("deflate", max_decoded_bytes=MIB, max_ratio=None)
    pieces = [body] if first == 0 else [body[:first], body[first:]]
    out = b"".join(b"".join(decoder.feed(piece)) for piece in pieces) + b"".join(decoder.finish())
    assert out == b"wrapped deflate body" * 50


def test_a_single_byte_deflate_body_is_invalid() -> None:
    decoder = Decoder("deflate", max_decoded_bytes=MIB, max_ratio=None)
    assert list(decoder.feed(b"x")) == []
    with pytest.raises(OutboundError) as error:
        list(decoder.finish())
    assert _kind(error) == "encoding"


async def test_redirect_bodies_are_not_read_in_full() -> None:
    budget = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=10 * MIB, output_bytes=1)
    handle = LEDGER.open(budget)
    try:
        with plain_fixture_server() as origin:
            origin.routes.responses["/big-redirect"] = (302, [("Location", "/final")], _noise(3, 4 * MIB))
            _serve(origin.routes, "/final", b"landed")
            result = await _stream(origin.port, "/big-redirect", max_bytes=1 * MIB, budget_handle=handle)
    finally:
        LEDGER.close(handle)
    assert bytes(result.value.body) == b"landed"  # type: ignore[attr-defined]
    assert budget.remaining_download > 10 * MIB - 256 * 1024


def test_an_explicit_transport_log_level_is_kept() -> None:
    script = (
        "import logging; logging.getLogger('httpcore2').setLevel(logging.DEBUG); "
        "import grenslan.network.client; print(logging.getLogger('httpcore2').level)"
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == str(logging.DEBUG)
    script = "import logging, grenslan.network.client; print(logging.getLogger('httpcore2').level)"
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == str(logging.INFO)
