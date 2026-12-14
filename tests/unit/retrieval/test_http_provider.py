"""The direct HTTP(S) retrieval provider against controlled fixture origins.

A capture's bytes, digest, URLs, redirects, status, media type and observation
time must match what the fixture served. A body that is cut short, oversized,
over-expanded or wrongly encoded is reported as a failed, incomplete retrieval
with no original, and nothing it partly wrote survives. Access refusals carry
no original. Diagnostics never reveal URL credentials, query values, headers
or bodies.
"""

from __future__ import annotations

import asyncio
import errno
import functools
import gzip
import hashlib
import logging
import os
import socket
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import anyio
import pytest
from boundary_fixtures import destination
from outbound_fixtures import SequencedResolver, StaticResolver, add_redirect, fixture_server, plain_fixture_server
from retrieval_fixtures import MIB, Cancel, budget, context

from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import HoldAdmission, ProviderResult, RetrievalRequest, RetrievalResult
from grenslan.retrieval import http, status
from grenslan.retrieval.holds import OriginHolds
from grenslan.retrieval.http import DirectHttpProvider, redact_url
from grenslan.retrieval.staging import RequestStaging
from grenslan.service.execution import LEDGER, InvocationBudget

from tls_fixtures import TlsMaterial, make_tls_material

LOOPBACK = ["127.0.0.1"]


def _made(directory: Path) -> Path:
    directory.mkdir(exist_ok=True)
    return directory


def _provider(
    *destinations: dict[str, Any], resolver: Any = None, tls: TlsMaterial | None = None, **options: Any
) -> DirectHttpProvider:
    scope = {"destinations": list(destinations), "public_web": False, "allow_outbound_http": True}
    return DirectHttpProvider(
        NetworkPolicy.from_scope(scope, retrieval=True),
        resolver=StaticResolver({"origin.test": LOOPBACK, "other.test": LOOPBACK}) if resolver is None else resolver,
        ssl_context=None if tls is None else tls.client_context(),
        **options,
    )


def _plain(port: int, **options: Any) -> DirectHttpProvider:
    return _provider(destination("origin.test", port, "http", private=True), **options)


async def _retrieve(
    provider: DirectHttpProvider, url: str, tmp_path: Path, *, request: RetrievalRequest | None = None, **settings: Any
) -> tuple[ProviderResult[RetrievalResult], bytes | None, list[Path]]:
    """Run one retrieval; returns the result, the staged bytes (if any) and what staging held before closing."""
    async with RequestStaging(max_temp_bytes=settings.pop("max_temp_bytes", 128 * MIB), root=tmp_path) as staging:
        with budget() as handle:
            result = await provider.retrieve(
                request or RetrievalRequest(url=url, freshness="default"), context(staging, handle, **settings)
            )
        content = None
        if result.value is not None and result.value.original is not None:
            with staging.open(result.value.original.handle) as stream:
                content = stream.read()
        held = sorted(path for path in tmp_path.rglob("*") if path.is_file() and path.suffix != ".owner")
    return result, content, held


def _codes(result: ProviderResult[RetrievalResult]) -> list[str]:
    return [issue.code for issue in result.issues]


@pytest.mark.gate("R-G02")
async def test_https_fixture_capture_matches(tmp_path: Path) -> None:
    tls = make_tls_material(_made(tmp_path / "tls"), hostnames=("origin.test",))
    body = b"<!doctype html><title>fixture</title>" + bytes(range(256)) * 400
    with fixture_server(tls) as origin:
        origin.routes.responses["/page"] = (200, [("Content-Type", "text/html; charset=utf-8"), ("ETag", '"e1"')], body)
        add_redirect(origin.routes, "/start", "/page", status=301)
        provider = _provider(destination("origin.test", origin.port, private=True), tls=tls)
        start = f"https://origin.test:{origin.port}/start"
        before = datetime.now(UTC)
        result, content, _ = await _retrieve(provider, start, _made(tmp_path / "staging"))
    assert result.outcome == "completed"
    value = result.value
    assert value is not None
    assert content == body
    assert value.original is not None
    assert value.original.sha256 == hashlib.sha256(body).hexdigest()
    assert value.original.size_bytes == len(body)
    assert value.original.media_type == "text/html"
    assert value.complete
    assert value.requested_url == start
    assert value.final_url == f"https://origin.test:{origin.port}/page"
    assert value.redirects == (start,)
    assert value.http_status == 200
    assert value.reported_media_type == "text/html; charset=utf-8"
    observed = datetime.fromisoformat(value.observed_at)
    assert before - timedelta(seconds=1) <= observed <= datetime.now(UTC)
    metadata = dict(value.safe_metadata)
    assert metadata["route"] == "http"
    assert metadata["etag"] == '"e1"'
    assert metadata["content_length"] == len(body)
    assert origin.routes.seen[-1].headers["user-agent"].startswith("grenslan/")


@pytest.mark.gate("R-G02")
async def test_plain_http_listed_local_fixture_capture_matches(tmp_path: Path) -> None:
    body = gzip.compress(b"plain text " * 5000)
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [("Content-Type", "text/plain"), ("Content-Encoding", "gzip")], body)
        result, content, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path)
    assert result.outcome == "completed"
    assert content == b"plain text " * 5000
    metadata = dict(result.value.safe_metadata)  # type: ignore[union-attr]
    assert metadata["content_encoding"] == "gzip"
    assert metadata["encoding_requested"] is True
    assert metadata["encoded_bytes"] == len(body)
    assert metadata["decoded_bytes"] == len(b"plain text " * 5000)


@pytest.mark.gate("R-G02")
@pytest.mark.gate("R-G13")
@pytest.mark.parametrize("variant", ["untrusted", "expired", "wrong_host"])
async def test_untrusted_expired_and_wrong_host_certificates_fail_as_tls(tmp_path: Path, variant: str) -> None:
    tls = make_tls_material(
        _made(tmp_path / "tls"),
        hostnames=("other.test",) if variant == "wrong_host" else ("origin.test",),
        expired=variant == "expired",
        self_signed=variant == "untrusted",
    )
    with fixture_server(tls) as origin:
        provider = _provider(destination("origin.test", origin.port, private=True), tls=tls)
        result, _, held = await _retrieve(provider, f"https://origin.test:{origin.port}/", _made(tmp_path / "staging"))
        seen = len(origin.routes.seen)
    assert result.outcome == "failed"
    assert _codes(result) == ["network_error"]
    assert "TLS" in result.issues[0].message
    assert not result.issues[0].retryable
    assert result.value is None
    assert seen == 0
    assert held == []


async def test_not_modified_with_conditional_request(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (304, [("ETag", '"e1"')], b"")
        request = RetrievalRequest(
            url=f"http://origin.test:{origin.port}/doc",
            freshness="revalidate",
            conditional_etag='"e1"',
            conditional_modified_since="Sat, 28 Nov 2026 12:00:00 GMT",
        )
        result, content, held = await _retrieve(_plain(origin.port), request.url, tmp_path, request=request)
        sent = origin.routes.seen[-1].headers
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.not_modified
    assert result.value.original is None
    assert result.value.http_status == 304
    assert content is None
    assert held == []
    assert sent["if-none-match"] == '"e1"'
    assert sent["if-modified-since"] == "Sat, 28 Nov 2026 12:00:00 GMT"
    assert sent["cache-control"] == "no-cache"


async def test_unconditional_304_is_a_failure(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (304, [], b"")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path)
    assert result.outcome == "failed"
    assert _codes(result) == ["retrieval_failed"]
    assert result.value is not None
    assert not result.value.complete
    assert not result.value.not_modified


async def test_empty_body_is_a_complete_empty_original(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/empty"] = (200, [("Content-Type", "text/plain")], b"")
        result, content, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/empty", tmp_path)
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.complete
    assert result.value.original is not None
    assert result.value.original.size_bytes == 0
    assert result.value.original.sha256 == hashlib.sha256(b"").hexdigest()
    assert content == b""


async def test_404_page_is_a_capture(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/missing"] = (404, [("Content-Type", "text/html")], b"<p>not here</p>")
        result, content, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/missing", tmp_path)
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.http_status == 404
    assert content == b"<p>not here</p>"


@pytest.mark.parametrize(
    ("status", "code", "retry_after", "expected_ms"),
    [
        (401, "unauthorized", None, None),
        (403, "access_restricted", None, None),
        (429, "rate_limited", "7", 7000),
        (429, "rate_limited", "date", 30_000),
    ],
)
async def test_401_403_429_are_failures_without_original(
    tmp_path: Path, status: int, code: str, retry_after: str | None, expected_ms: int | None
) -> None:
    headers = [("Content-Type", "text/html")]
    if retry_after == "date":
        headers.append(("Retry-After", format_datetime(datetime.now(UTC) + timedelta(seconds=31), usegmt=True)))
    elif retry_after is not None:
        headers.append(("Retry-After", retry_after))
    with plain_fixture_server() as origin:
        origin.routes.responses["/door"] = (status, headers, b"<p>go away</p>" * 100)
        result, content, held = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/door", tmp_path)
    assert result.outcome == "failed"
    assert _codes(result) == [code]
    assert result.value is not None
    assert result.value.http_status == status
    assert result.value.original is None
    assert not result.value.complete
    assert content is None
    assert held == []
    assert result.value.inspection_prefix is None
    issue = result.issues[0]
    assert issue.retry_after_ms == result.value.retry_after_ms
    if expected_ms is None:
        assert issue.retry_after_ms is None
    else:
        assert issue.retryable
        assert issue.retry_after_ms is not None
        assert expected_ms - 2000 <= issue.retry_after_ms <= expected_ms + 2000


@pytest.mark.parametrize("case", ["truncated", "expanded", "oversized", "bad_encoding"])
async def test_truncated_expanded_oversized_and_bad_encoding_report_incomplete(tmp_path: Path, case: str) -> None:
    settings: dict[str, Any] = {}
    headers: list[tuple[str, str]] = [("Content-Type", "application/pdf")]
    body = bytes(300_000)
    if case == "expanded":
        body = gzip.compress(bytes(8 * MIB))
        headers.append(("Content-Encoding", "gzip"))
        settings["max_expansion_bytes"] = 1 * MIB
    elif case == "oversized":
        settings["max_download_bytes"] = 100_000
    elif case == "bad_encoding":
        body = b"\x1f\x8b\x08\x00" + bytes(1000)
        headers.append(("Content-Encoding", "gzip"))
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, headers, body)
        if case == "truncated":
            origin.routes.truncated.add("/doc")
        result, content, held = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path, **settings
        )
    assert result.outcome == "failed"
    assert _codes(result) == ["retrieval_failed"]
    assert result.value is not None
    assert not result.value.complete
    assert result.value.original is None
    assert result.value.http_status == 200
    assert content is None
    assert held == []


@pytest.mark.gate("R-G22")
async def test_temp_limit_is_retrieval_failed(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [], bytes(50_000))
        result, _, held = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path, max_temp_bytes=10_000
        )
    assert result.outcome == "failed"
    assert _codes(result) == ["retrieval_failed"]
    assert result.value is not None
    assert result.value.original is None
    assert held == []


async def test_cancellation_leaves_nothing(tmp_path: Path) -> None:
    cancellation = Cancel()
    with plain_fixture_server() as origin:
        origin.routes.responses["/slow"] = (200, [], bytes(200))
        origin.routes.slow["/slow"] = (0.0, 0.05)
        async with anyio.create_task_group() as group:
            group.start_soon(_cancel_after, cancellation, 0.4)
            result, content, held = await _retrieve(
                _plain(origin.port), f"http://origin.test:{origin.port}/slow", tmp_path, cancellation=cancellation
            )
    assert result.outcome == "cancelled"
    assert _codes(result) == ["cancelled"]
    assert content is None
    assert held == []


async def _cancel_after(cancellation: Cancel, seconds: float) -> None:
    await anyio.sleep(seconds)
    cancellation.cancel()


async def test_deadline_is_timed_out(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/slow"] = (200, [], bytes(200))
        origin.routes.slow["/slow"] = (0.0, 0.05)
        result, content, held = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/slow", tmp_path, seconds=0.5
        )
    assert result.outcome == "timed_out"
    assert _codes(result) == ["timeout"]
    assert content is None
    assert held == []


async def test_retry_only_before_any_response(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [], b"second time lucky")
        origin.routes.responses["/cut"] = (200, [], bytes(10_000))
        origin.routes.truncated.add("/cut")
        # The first lookup answers an address nothing listens on, so the first connection is refused.
        resolver = SequencedResolver({"origin.test": [["127.0.0.2"], LOOPBACK]})
        provider = _provider(destination("origin.test", origin.port, "http", private=True), resolver=resolver)
        retried, content, _ = await _retrieve(
            provider, f"http://origin.test:{origin.port}/doc", tmp_path, max_retries=2
        )
        cut, _, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/cut", tmp_path, max_retries=2
        )
        cut_requests = [seen.path for seen in origin.routes.seen if seen.path == "/cut"]
    assert retried.outcome == "completed"
    assert content == b"second time lucky"
    assert cut.outcome == "failed"
    assert cut_requests == ["/cut"]


async def test_userinfo_url_is_refused_and_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with plain_fixture_server() as origin:
        url = f"http://alice:s3cretpw@origin.test:{origin.port}/doc"
        result, _, _ = await _retrieve(_plain(origin.port), url, tmp_path)
        seen = len(origin.routes.seen)
    assert result.outcome == "failed"
    assert _codes(result) == ["invalid_request"]
    assert seen == 0
    text = caplog.text + " ".join(issue.message for issue in result.issues)
    assert "alice" not in text
    assert "s3cretpw" not in text


async def test_diagnostics_redact_query_values_and_never_include_headers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with plain_fixture_server() as origin:
        path = "/doc?token=T0KENVALUE&page=2"
        origin.routes.responses[path] = (200, [("Set-Cookie", "session=C00KIEVALUE")], bytes(10_000))
        origin.routes.truncated.add(path)
        url = f"http://origin.test:{origin.port}/doc?token=T0KENVALUE&page=2"
        result, _, _ = await _retrieve(_plain(origin.port), url, tmp_path)
    assert result.outcome == "failed"
    text = caplog.text + " ".join(issue.message for issue in result.issues)
    assert "token=redacted" in caplog.text
    for secret in ("T0KENVALUE", "C00KIEVALUE", "session="):
        assert secret not in text
    assert all(value != "session=C00KIEVALUE" for _, value in result.value.safe_metadata)  # type: ignore[union-attr]


def test_redact_url() -> None:
    assert (
        redact_url("https://u:p@example.org:8443/a/b?x=1&y=&z#frag")
        == "https://example.org:8443/a/b?x=redacted&y=redacted&z"
    )
    assert redact_url("not a url at all") == "<invalid URL>"
    assert redact_url("http://[::1/") == "<invalid URL>"


async def test_cache_only_and_request_profile_are_unsupported(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        url = f"http://origin.test:{origin.port}/doc"
        cached, _, _ = await _retrieve(
            _plain(origin.port), url, tmp_path, request=RetrievalRequest(url=url, freshness="cache_only")
        )
        profiled, _, _ = await _retrieve(
            _plain(origin.port),
            url,
            tmp_path,
            request=RetrievalRequest(url=url, freshness="default", request_profile="p"),
        )
        seen = len(origin.routes.seen)
    assert (cached.outcome, _codes(cached)) == ("failed", ["unsupported_capability"])
    assert (profiled.outcome, _codes(profiled)) == ("failed", ["unsupported_capability"])
    assert seen == 0


@contextmanager
def _keep_alive_origin() -> Iterator[tuple[int, list[int]]]:
    """An HTTP/1.1 origin that keeps connections open and records one entry per connection accepted."""
    listener = socket.create_server(("127.0.0.1", 0))
    connections: list[int] = []
    stop = threading.Event()

    def handle(connection: socket.socket) -> None:
        with connection:
            buffer = b""
            while not stop.is_set():
                try:
                    data = connection.recv(4096)
                except OSError:
                    return
                if not data:
                    return
                buffer += data
                while b"\r\n\r\n" in buffer:
                    _, buffer = buffer.split(b"\r\n\r\n", 1)
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

    def accept() -> None:
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                connection, address = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            connections.append(address[1])
            threading.Thread(target=handle, args=(connection,), daemon=True).start()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], connections
    finally:
        stop.set()
        thread.join(timeout=5)
        listener.close()


async def test_each_call_uses_a_fresh_connection(tmp_path: Path) -> None:
    with _keep_alive_origin() as (port, connections):
        provider = _plain(port)
        for _ in range(2):
            result, content, _ = await _retrieve(provider, f"http://origin.test:{port}/", tmp_path)
            assert result.outcome == "completed"
            assert content == b"ok"
    assert len(connections) == 2


class _FullDisk(RequestStaging):
    async def stage(self, chunks: Any, media_type: str) -> Any:
        async for _ in chunks:
            raise OSError(errno.ENOSPC, "No space left on device")
        raise OSError(errno.ENOSPC, "No space left on device")


async def test_a_full_disk_is_a_resource_limit(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [], bytes(10_000))
        async with _FullDisk(max_temp_bytes=1_000_000, root=tmp_path) as staging:
            with budget() as handle:
                result = await _plain(origin.port).retrieve(
                    RetrievalRequest(url=f"http://origin.test:{origin.port}/doc", freshness="default"),
                    context(staging, handle),
                )
    assert result.outcome == "failed"
    assert _codes(result) == ["resource_limit"]
    assert result.value is not None
    assert result.value.original is None


def _descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


async def test_failures_leak_no_descriptor(tmp_path: Path) -> None:
    def serve() -> Any:
        server = plain_fixture_server()
        origin = server.__enter__()
        origin.routes.responses["/cut"] = (200, [], bytes(100_000))
        origin.routes.truncated.add("/cut")
        origin.routes.responses["/slow"] = (200, [], bytes(200))
        origin.routes.slow["/slow"] = (0.0, 0.05)
        return server, origin

    server, origin = serve()
    await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/cut", tmp_path)  # warm up imports
    server.__exit__(None, None, None)
    before = _descriptors()
    server, origin = serve()
    for _ in range(3):
        await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/cut", tmp_path)
        await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/slow", tmp_path, seconds=0.3)
    server.__exit__(None, None, None)  # joins the fixture's handler threads and closes their sockets
    assert _descriptors() <= before


async def test_a_redirect_to_a_denied_destination_keeps_its_history(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        add_redirect(origin.routes, "/go", "https://forbidden.test/")
        url = f"http://origin.test:{origin.port}/go"
        result, original, _ = await _retrieve(_plain(origin.port), url, tmp_path)
    assert result.outcome == "failed"
    assert _codes(result) == ["retrieval_failed"]
    assert "redirected" in result.issues[0].message
    assert result.value is not None
    assert (result.value.final_url, result.value.http_status, result.value.complete) == (url, 302, False)
    assert original is None


async def test_a_bodyless_answer_records_no_content_coding(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/same"] = (304, [("Content-Encoding", "br"), ("ETag", '"v1"')], b"")
        request = RetrievalRequest(
            url=f"http://origin.test:{origin.port}/same", freshness="revalidate", conditional_etag='"v1"'
        )
        result, _, _ = await _retrieve(_plain(origin.port), request.url, tmp_path, request=request)
    assert result.outcome == "completed"
    assert result.value is not None
    names = [name for name, _ in result.value.safe_metadata]
    assert "content_encoding" not in names
    assert result.value.retrieval_conditions == ()


Response = tuple[int, list[tuple[str, str]], bytes]

CLOUDFLARE_INTERSTITIAL = (
    b"<!doctype html><html><head><title>Just a moment...</title></head>"
    b'<body class="cf-challenge-running"><div id="challenge-form"></div>'
    b'<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/jsch/v1"></script></body></html>'
)


def _in_turn(origin: Any, path: str, responses: Sequence[Response]) -> None:
    """Answer ``path`` with each response in turn, repeating the last one once the others are used."""
    answered: list[str] = []

    def generate(full_path: str) -> Any:
        status, headers, body = responses[min(len(answered), len(responses) - 1)]
        answered.append(full_path)
        return status, headers, len(body), [body]

    origin.routes.generated[path] = generate


def _count(origin: Any, path: str) -> int:
    return sum(1 for seen in origin.routes.seen if seen.path == path)


def _retried(result: ProviderResult[RetrievalResult]) -> list[str]:
    assert result.value is not None
    return [condition for condition in result.value.retrieval_conditions if condition.startswith("retried:")]


@pytest.mark.parametrize("first", [503, 408, 425, 429])
async def test_503_then_200_is_retried_and_recorded(tmp_path: Path, first: int) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/flaky", [(first, [], b"busy"), (200, [("Content-Type", "text/plain")], b"the page")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/flaky", tmp_path, max_retries=2
        )
        count = _count(origin, "/flaky")
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.http_status == 200
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]
    assert count == 2


async def test_404_is_not_retried(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/missing", [(404, [], b"not here"), (200, [], b"found")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/missing", tmp_path, max_retries=2
        )
        count = _count(origin, "/missing")
    assert result.outcome == "completed"
    assert content == b"not here"
    assert _retried(result) == []
    assert count == 1


@pytest.mark.parametrize(
    "marker", [("cf-mitigated", "challenge"), ("x-px-blocked", "1")], ids=["cloudflare", "perimeterx"]
)
async def test_challenge_header_503_is_not_retried(tmp_path: Path, marker: tuple[str, str]) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/guarded", [(503, [marker], b"wait"), (200, [], b"open")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/guarded", tmp_path, max_retries=2
        )
        count = _count(origin, "/guarded")
    assert count == 1
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.http_status == 503
    assert content == b"wait"
    assert _retried(result) == []


async def test_body_marked_503_is_not_retried(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        page = (503, [("Content-Type", "text/html")], CLOUDFLARE_INTERSTITIAL)
        _in_turn(origin, "/guarded", [page, (200, [], b"open")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/guarded", tmp_path, max_retries=2
        )
        count = _count(origin, "/guarded")
    assert count == 1
    assert result.outcome == "completed"
    assert content == CLOUDFLARE_INTERSTITIAL
    assert _retried(result) == []


async def test_retry_after_beyond_deadline_is_not_retried(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [("Retry-After", "3600")], b"slow down"), (200, [], b"open")])
        result, _, held = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/limited", tmp_path, max_retries=2
        )
        count = _count(origin, "/limited")
    assert count == 1
    assert result.outcome == "failed"
    assert _codes(result) == ["rate_limited"]
    assert result.issues[0].retry_after_ms == 3_600_000
    assert result.issues[0].retryable
    assert result.value is not None
    assert result.value.retry_after_ms == 3_600_000
    assert held == []


async def test_max_retries_zero_means_one_attempt(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/flaky", [(503, [], b"busy"), (200, [], b"the page")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/flaky", tmp_path, max_retries=0
        )
        count = _count(origin, "/flaky")
    assert count == 1
    assert result.outcome == "completed"
    assert content == b"busy"
    assert _retried(result) == []


async def test_always_502_exhausts_retries(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/down", [(502, [("Content-Type", "text/html")], b"<p>bad gateway</p>")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/down", tmp_path, max_retries=2
        )
        count = _count(origin, "/down")
    assert count == 3
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.http_status == 502
    assert result.value.original is not None
    assert content == b"<p>bad gateway</p>"
    assert result.issues == ()
    assert _retried(result) == ["retried:2"]


async def test_redirect_into_503_retries_from_the_requested_url(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        add_redirect(origin.routes, "/start", "/flaky")
        _in_turn(origin, "/flaky", [(503, [], b"busy"), (200, [], b"the page")])
        start = f"http://origin.test:{origin.port}/start"
        result, content, _ = await _retrieve(_plain(origin.port), start, tmp_path, max_retries=1)
        paths = [seen.path for seen in origin.routes.seen]
    assert paths == ["/start", "/flaky", "/start", "/flaky"]
    assert result.outcome == "completed"
    assert content == b"the page"
    assert result.value is not None
    assert result.value.redirects == (start,)
    assert _retried(result) == ["retried:1"]


async def test_refused_body_prefix_is_kept_in_memory_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    body = b"<p>PR3F1XMARK refused</p>" + bytes(range(256)) * 8
    with plain_fixture_server() as origin:
        origin.routes.responses["/door"] = (403, [("Content-Type", "text/html")], body)
        url = f"http://origin.test:{origin.port}/door"
        request = RetrievalRequest(url=url, freshness="default", inspect_refused_bytes=100)
        result, content, held = await _retrieve(_plain(origin.port), url, tmp_path, request=request)
    assert result.outcome == "failed"
    assert _codes(result) == ["access_restricted"]
    assert result.value is not None
    assert result.value.inspection_prefix == body[:100]
    assert result.value.original is None
    assert content is None
    assert held == []
    assert "PR3F1XMARK" not in caplog.text


async def test_prefix_is_only_for_refused_statuses(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/missing"] = (404, [], b"not here")
        url = f"http://origin.test:{origin.port}/missing"
        request = RetrievalRequest(url=url, freshness="default", inspect_refused_bytes=100)
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, request=request)
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.inspection_prefix is None
    assert content == b"not here"


async def test_407_is_access_restricted(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/proxy"] = (407, [("Proxy-Authenticate", "Basic")], b"<p>proxy</p>")
        url = f"http://origin.test:{origin.port}/proxy"
        request = RetrievalRequest(url=url, freshness="default", inspect_refused_bytes=5)
        result, content, held = await _retrieve(_plain(origin.port), url, tmp_path, request=request, max_retries=2)
        count = _count(origin, "/proxy")
    assert count == 1
    assert result.outcome == "failed"
    assert _codes(result) == ["access_restricted"]
    assert result.issues[0].message == "the source requires proxy authentication"
    assert not result.issues[0].retryable
    assert result.value is not None
    assert result.value.http_status == 407
    assert result.value.original is None
    assert result.value.inspection_prefix == b"<p>pr"
    assert content is None
    assert held == []


async def test_retry_after_is_reported_for_any_status(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/gone"] = (410, [("Retry-After", "120")], b"gone")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/gone", tmp_path)
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.retry_after_ms == 120_000
    assert result.issues == ()


async def test_cancel_during_backoff_leaves_nothing_staged(tmp_path: Path) -> None:
    cancellation = Cancel()
    with plain_fixture_server() as origin:
        _in_turn(origin, "/busy", [(503, [("Retry-After", "5")], b"busy" * 1000), (200, [], b"the page")])
        async with anyio.create_task_group() as group:
            group.start_soon(_cancel_after, cancellation, 0.5)
            result, content, held = await _retrieve(
                _plain(origin.port),
                f"http://origin.test:{origin.port}/busy",
                tmp_path,
                cancellation=cancellation,
                max_retries=1,
            )
        count = _count(origin, "/busy")
    assert count == 1
    assert result.outcome == "cancelled"
    assert _codes(result) == ["cancelled"]
    assert content is None
    assert held == []


async def test_each_attempt_charges_the_download_allowance(tmp_path: Path) -> None:
    allowance = InvocationBudget(deadline=time.monotonic() + 600, download_bytes=MIB, output_bytes=1)
    handle = LEDGER.open(allowance)
    try:
        with plain_fixture_server() as origin:
            _in_turn(origin, "/flaky", [(503, [], bytes(5000)), (200, [], bytes(3000))])
            url = f"http://origin.test:{origin.port}/flaky"
            async with RequestStaging(max_temp_bytes=MIB, root=tmp_path) as staging:
                result = await _plain(origin.port).retrieve(
                    RetrievalRequest(url=url, freshness="default"), context(staging, handle, max_retries=1)
                )
    finally:
        LEDGER.close(handle)
    assert result.outcome == "completed"
    assert _retried(result) == ["retried:1"]
    assert allowance.download_bytes - allowance.remaining_download == 8000


async def test_connection_failures_count_as_retries(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [], b"second time lucky")
        resolver = SequencedResolver({"origin.test": [["127.0.0.2"], LOOPBACK]})
        provider = _provider(destination("origin.test", origin.port, "http", private=True), resolver=resolver)
        result, content, _ = await _retrieve(provider, f"http://origin.test:{origin.port}/doc", tmp_path, max_retries=2)
    assert result.outcome == "completed"
    assert content == b"second time lucky"
    assert _retried(result) == ["retried:1"]


async def test_429_with_a_short_retry_after_is_retried_after_it(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [("Retry-After", "1")], b"slow down"), (200, [], b"the page")])
        started = time.monotonic()
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/limited", tmp_path, max_retries=1
        )
        elapsed = time.monotonic() - started
        count = _count(origin, "/limited")
    assert count == 2
    assert elapsed >= 1.0
    assert result.outcome == "completed"
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]


async def test_marked_429_is_not_retried_and_keeps_its_prefix(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(
            origin, "/limited", [(429, [("Content-Type", "text/html")], CLOUDFLARE_INTERSTITIAL), (200, [], b"ok")]
        )
        url = f"http://origin.test:{origin.port}/limited"
        request = RetrievalRequest(url=url, freshness="default", inspect_refused_bytes=len(CLOUDFLARE_INTERSTITIAL))
        result, content, held = await _retrieve(_plain(origin.port), url, tmp_path, request=request, max_retries=2)
        count = _count(origin, "/limited")
    assert count == 1
    assert result.outcome == "failed"
    assert _codes(result) == ["rate_limited"]
    assert result.value is not None
    assert result.value.inspection_prefix == CLOUDFLARE_INTERSTITIAL
    assert result.value.original is None
    assert content is None
    assert held == []


@pytest.mark.parametrize("requested", [100, None])
async def test_a_marker_beyond_the_inspected_prefix_does_not_block_a_retry(
    tmp_path: Path, requested: int | None
) -> None:
    padding = 200 if requested is not None else status.DEFAULT_INSPECT_BYTES + 1000
    body = b"<p>" + b"x" * padding + b"</p>" + CLOUDFLARE_INTERSTITIAL
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [("Content-Type", "text/html")], body), (200, [], b"the page")])
        url = f"http://origin.test:{origin.port}/limited"
        request = RetrievalRequest(url=url, freshness="default", inspect_refused_bytes=requested)
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, request=request, max_retries=1)
        count = _count(origin, "/limited")
    assert count == 2
    assert result.outcome == "completed"
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]


async def test_a_repeated_challenge_header_blocks_a_retry(tmp_path: Path) -> None:
    headers = [("cf-mitigated", "none"), ("cf-mitigated", "challenge")]
    with plain_fixture_server() as origin:
        _in_turn(origin, "/guarded", [(503, headers, b"wait"), (200, [], b"open")])
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/guarded", tmp_path, max_retries=2
        )
        count = _count(origin, "/guarded")
    assert count == 1
    assert result.outcome == "completed"
    assert content == b"wait"
    assert _retried(result) == []


async def test_a_slow_prefix_read_leaves_no_retry_and_answers_by_the_deadline(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        # The Retry-After fits when the head arrives, but not once the slow body has been read.
        origin.routes.responses["/busy"] = (503, [("Retry-After", "1")], b"b" * 24)
        origin.routes.slow["/busy"] = (0.0, 0.05)
        started = time.monotonic()
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/busy", tmp_path, seconds=2.0, max_retries=2
        )
        elapsed = time.monotonic() - started
        count = _count(origin, "/busy")
    assert count == 1
    assert elapsed < 2.0 + 0.25
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.http_status == 503
    assert result.value.retry_after_ms == 1000
    assert content == b"b" * 24
    assert _retried(result) == []


@pytest.mark.parametrize("first", [503, 429])
async def test_a_retry_after_that_fits_only_when_clipped_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: int
) -> None:
    # The largest spread makes the pause run past the remaining time, so it is clipped to all of it.
    monkeypatch.setattr(http, "retry_delay_s", functools.partial(status.retry_delay_s, rng=lambda: 1.0))
    with plain_fixture_server() as origin:
        _in_turn(origin, "/busy", [(first, [("Retry-After", "1")], b"busy"), (200, [], b"the page")])
        result, _, held = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/busy", tmp_path, seconds=1.08, max_retries=2
        )
        count = _count(origin, "/busy")
    assert count == 1
    assert result.outcome != "timed_out"
    assert result.value is not None
    assert result.value.http_status == first
    assert result.value.retry_after_ms == 1000
    if first == 429:
        assert _codes(result) == ["rate_limited"]
        assert result.issues[0].retry_after_ms == 1000
        assert held == []
    else:
        assert result.outcome == "completed"


async def test_a_refusal_prefix_cut_short_is_logged_without_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    body = b"PR3F1XMARK" + bytes(20_000)
    allowance = InvocationBudget(deadline=time.monotonic() + 600, download_bytes=50, output_bytes=1)
    handle = LEDGER.open(allowance)
    try:
        with plain_fixture_server() as origin:
            origin.routes.responses["/door"] = (403, [], body)
            url = f"http://origin.test:{origin.port}/door?token=T0KENVALUE"
            origin.routes.responses["/door?token=T0KENVALUE"] = (403, [], body)
            async with RequestStaging(max_temp_bytes=MIB, root=tmp_path) as staging:
                result = await _plain(origin.port).retrieve(
                    RetrievalRequest(url=url, freshness="default", inspect_refused_bytes=10_000),
                    context(staging, handle),
                )
    finally:
        LEDGER.close(handle)
    assert result.outcome == "failed"
    assert _codes(result) == ["access_restricted"]
    assert result.value is not None
    assert result.value.inspection_prefix is not None
    assert len(result.value.inspection_prefix) < 10_000
    cut = [record for record in caplog.records if "cut short" in record.getMessage()]
    assert len(cut) == 1
    assert cut[0].levelno == logging.INFO
    assert "token=redacted" in cut[0].getMessage()
    assert "PR3F1XMARK" not in caplog.text
    assert "T0KENVALUE" not in caplog.text
    assert "PR3F1XMARK" not in repr(result)


class _Clock:
    """A monotonic clock under the test's control."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_a_retry_keeps_room_for_an_attempt_as_long_as_the_last(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _Clock(100.0)
    monkeypatch.setattr(time, "monotonic", clock)
    monkeypatch.setattr(http, "retry_delay_s", functools.partial(status.retry_delay_s, rng=lambda: 0.999999))
    # The attempt took 0.4 s and 1 s is left: the pause leaves at least 0.4 s for the next attempt.
    pause = http._fitting_pause(5, None, deadline=101.0, started=99.6)
    assert pause is not None
    assert 1.0 - pause >= 0.4
    # 0.35 s left is less than the 0.4 s the attempt took: no retry, the response is the answer.
    assert http._fitting_pause(5, None, deadline=100.35, started=99.6) is None
    # A fast attempt still reserves the minimum: 0.2 s left gives no retry.
    assert http._fitting_pause(5, None, deadline=100.2, started=99.99) is None
    # A Retry-After needs the reserve after it as well.
    assert http._fitting_pause(0, 1000, deadline=101.2, started=99.99) is None
    pause = http._fitting_pause(0, 1000, deadline=101.5, started=99.99)
    assert pause is not None
    assert 1.0 <= pause <= 1.25


async def test_a_source_that_always_fails_is_answered_before_the_deadline_with_its_last_page(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/down", [(502, [("Content-Type", "text/html")], b"<p>bad gateway</p>")])
        started = time.monotonic()
        result, content, _ = await _retrieve(
            _plain(origin.port), f"http://origin.test:{origin.port}/down", tmp_path, seconds=1.5, max_retries=50
        )
        elapsed = time.monotonic() - started
        count = _count(origin, "/down")
    # The deadline, not max_retries, ends the retries: the last 502 is answered, not cut off as a timeout.
    assert result.outcome == "completed"
    assert result.value is not None
    assert result.value.http_status == 502
    assert content == b"<p>bad gateway</p>"
    (condition,) = _retried(result)
    assert int(condition.partition(":")[2]) == count - 1 >= 1
    assert count < 51
    assert elapsed < 1.5


# Origin holds


class _Gate:
    """An ``OriginGate`` that records its calls and answers each ``admit`` from ``answers`` in turn."""

    def __init__(self, *answers: HoldAdmission) -> None:
        self.answers = list(answers)
        self.admitted: list[tuple[str, float, float]] = []
        self.held: list[tuple[str, int]] = []

    async def admit(self, url: str, *, deadline_monotonic: float, reserve_s: float) -> HoldAdmission:
        self.admitted.append((url, deadline_monotonic, reserve_s))
        return self.answers.pop(0) if self.answers else HoldAdmission(True)

    def hold(self, url: str, retry_after_ms: int) -> None:
        self.held.append((url, retry_after_ms))


async def test_a_held_origin_without_room_is_answered_rate_limited_without_a_request(tmp_path: Path) -> None:
    gate = _Gate(HoldAdmission(False, retry_after_ms=4321))
    with plain_fixture_server() as origin:
        origin.routes.responses["/page"] = (200, [], b"the page")
        url = f"http://origin.test:{origin.port}/page"
        result, content, held = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=2)
        count = len(origin.routes.seen)
    assert count == 0
    assert result.outcome == "failed"
    assert result.value is None
    (issue,) = result.issues
    assert issue.code == "rate_limited"
    assert issue.message == "the origin asked for a pause before further requests"
    assert issue.retryable
    assert issue.retry_after_ms == 4321
    assert content is None
    assert held == []
    ((admitted_url, _, reserve),) = gate.admitted
    assert admitted_url == url
    assert reserve == status.MIN_RETRY_RESERVE_S


async def test_a_waited_hold_records_origin_hold_waited(tmp_path: Path) -> None:
    gate = _Gate(HoldAdmission(True, waited=True))
    with plain_fixture_server() as origin:
        origin.routes.responses["/page"] = (200, [("Content-Type", "text/plain")], b"the page")
        url = f"http://origin.test:{origin.port}/page"
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate)
    assert result.outcome == "completed"
    assert content == b"the page"
    assert result.value is not None
    assert result.value.retrieval_conditions == ("origin_hold_waited",)


async def test_an_unwaited_admission_records_no_condition(tmp_path: Path) -> None:
    gate = _Gate()
    with plain_fixture_server() as origin:
        origin.routes.responses["/page"] = (200, [("Content-Type", "text/plain")], b"the page")
        url = f"http://origin.test:{origin.port}/page"
        result, _, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate)
    assert result.value is not None
    assert result.value.retrieval_conditions == ()
    assert len(gate.admitted) == 1


async def test_each_retry_is_admitted_with_a_reserve_as_long_as_the_last_attempt(tmp_path: Path) -> None:
    gate = _Gate()
    with plain_fixture_server() as origin:
        answered: list[str] = []

        def slow_then_open(full_path: str) -> Any:
            answered.append(full_path)
            if len(answered) == 1:
                time.sleep(0.4)
                return 503, [], 4, [b"busy"]
            return 200, [], 8, [b"the page"]

        origin.routes.generated["/flaky"] = slow_then_open
        url = f"http://origin.test:{origin.port}/flaky"
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=1)
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]
    assert [admitted[0] for admitted in gate.admitted] == [url, url]
    assert gate.admitted[0][2] == status.MIN_RETRY_RESERVE_S
    assert gate.admitted[1][2] >= 0.4
    assert gate.held == []


async def test_a_retry_refused_by_a_hold_does_not_answer_the_earlier_response(tmp_path: Path) -> None:
    gate = _Gate(HoldAdmission(True), HoldAdmission(False, retry_after_ms=900))
    with plain_fixture_server() as origin:
        _in_turn(origin, "/flaky", [(503, [("Content-Type", "text/plain")], b"busy"), (200, [], b"the page")])
        url = f"http://origin.test:{origin.port}/flaky"
        result, content, held = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=1)
        count = _count(origin, "/flaky")
    assert count == 1
    assert result.outcome == "failed"
    assert result.value is None
    assert [(issue.code, issue.retry_after_ms) for issue in result.issues] == [("rate_limited", 900)]
    assert content is None
    assert held == []


@pytest.mark.parametrize("first", [429, 503])
async def test_a_retried_response_with_retry_after_creates_a_hold_for_its_final_url(tmp_path: Path, first: int) -> None:
    gate = _Gate()
    with plain_fixture_server() as origin:
        add_redirect(origin.routes, "/a", "/b")
        _in_turn(origin, "/b", [(first, [("Retry-After", "1")], b"slow down"), (200, [], b"the page")])
        start = f"http://origin.test:{origin.port}/a"
        result, content, _ = await _retrieve(_plain(origin.port), start, tmp_path, origin_gate=gate, max_retries=1)
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]
    assert gate.held == [(f"http://origin.test:{origin.port}/b", 1000)]
    assert [admitted[0] for admitted in gate.admitted] == [start, start]


async def test_a_final_429_with_retry_after_is_left_to_the_core_to_hold(tmp_path: Path) -> None:
    gate = _Gate()
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [("Retry-After", "1")], b"slow down")])
        url = f"http://origin.test:{origin.port}/limited"
        result, _, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=0)
    assert _codes(result) == ["rate_limited"]
    assert result.value is not None
    assert result.value.retry_after_ms == 1000
    assert gate.held == []


async def test_a_429_without_retry_after_creates_no_hold(tmp_path: Path) -> None:
    gate = _Gate()
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [], b"slow down"), (200, [], b"the page")])
        url = f"http://origin.test:{origin.port}/limited"
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=1)
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]
    assert gate.held == []


async def test_a_retried_response_of_another_status_with_retry_after_creates_no_hold(tmp_path: Path) -> None:
    gate = _Gate()
    with plain_fixture_server() as origin:
        _in_turn(origin, "/flaky", [(502, [("Retry-After", "1")], b"bad gateway"), (200, [], b"the page")])
        url = f"http://origin.test:{origin.port}/flaky"
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=1)
    assert content == b"the page"
    assert _retried(result) == ["retried:1"]
    assert gate.held == []


@pytest.mark.parametrize(
    "marker", [("cf-mitigated", "challenge"), ("x-px-blocked", "1")], ids=["cloudflare", "perimeterx"]
)
async def test_a_challenge_marked_429_creates_no_hold(tmp_path: Path, marker: tuple[str, str]) -> None:
    gate = _Gate()
    headers = [marker, ("Retry-After", "1")]
    with plain_fixture_server() as origin:
        _in_turn(origin, "/guarded", [(429, headers, b"wait"), (200, [], b"open")])
        url = f"http://origin.test:{origin.port}/guarded"
        result, _, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=2)
        count = _count(origin, "/guarded")
    assert count == 1
    assert _codes(result) == ["rate_limited"]
    assert gate.held == []


async def test_no_gate_keeps_the_existing_behavior(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [("Retry-After", "1")], b"slow down"), (200, [], b"the page")])
        url = f"http://origin.test:{origin.port}/limited"
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, max_retries=1)
        count = _count(origin, "/limited")
    assert count == 2
    assert content == b"the page"
    assert result.value is not None
    assert result.value.retrieval_conditions == ("retried:1",)


async def test_a_real_hold_from_a_retry_does_not_delay_that_retry(tmp_path: Path) -> None:
    gate = OriginHolds(max_hold_ms=600_000, max_entries=16)
    with plain_fixture_server() as origin:
        _in_turn(origin, "/limited", [(429, [("Retry-After", "1")], b"slow down"), (200, [], b"the page")])
        url = f"http://origin.test:{origin.port}/limited"
        result, content, _ = await _retrieve(_plain(origin.port), url, tmp_path, origin_gate=gate, max_retries=1)
    assert content == b"the page"
    assert result.value is not None
    assert result.value.retrieval_conditions == ("retried:1",)


async def test_a_call_canceled_while_waiting_for_a_hold_returns_at_once_without_a_request(tmp_path: Path) -> None:
    gate = OriginHolds(max_hold_ms=600_000, max_entries=16)
    cancellation = Cancel()
    with plain_fixture_server() as origin:
        origin.routes.responses["/page"] = (200, [], b"the page")
        url = f"http://origin.test:{origin.port}/page"
        gate.hold(url, 5000)
        started = time.monotonic()
        async with anyio.create_task_group() as group:
            group.start_soon(_cancel_after, cancellation, 0.2)
            result, content, held = await _retrieve(
                _plain(origin.port), url, tmp_path, origin_gate=gate, cancellation=cancellation
            )
        elapsed = time.monotonic() - started
        count = len(origin.routes.seen)
    assert elapsed < 2.0
    assert count == 0
    assert result.outcome == "cancelled"
    assert _codes(result) == ["cancelled"]
    assert content is None
    assert held == []


async def test_the_px_block_header_is_reported(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/held"] = (403, [("Content-Type", "text/html"), ("X-PX-Blocked", "1")], b"<p>no</p>")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/held", tmp_path)
    assert result.value is not None
    assert dict(result.value.safe_metadata)["x_px_blocked"] == "1"


async def test_a_repeated_px_header_reports_the_marked_value(tmp_path: Path) -> None:
    headers = [("Content-Type", "text/html"), ("x-px-blocked", "0"), ("x-px-blocked", "1")]
    with plain_fixture_server() as origin:
        origin.routes.responses["/held"] = (403, headers, b"<p>no</p>")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/held", tmp_path)
    assert result.value is not None
    assert dict(result.value.safe_metadata)["x_px_blocked"] == "1"


async def test_cache_control_is_reported_in_safe_metadata(tmp_path: Path) -> None:
    with plain_fixture_server() as origin:
        headers = [("Content-Type", "text/plain"), ("Cache-Control", "private"), ("Cache-Control", "no-store")]
        origin.routes.responses["/doc"] = (200, headers, b"text")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path)
    assert result.value is not None
    assert dict(result.value.safe_metadata)["cache_control"] == "private, no-store"


@pytest.mark.parametrize("value", ["x" * 1025, "no-store\x01"])
async def test_an_oversized_or_controlled_cache_control_is_omitted(tmp_path: Path, value: str) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [("Content-Type", "text/plain"), ("Cache-Control", value)], b"text")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path)
    assert result.value is not None
    assert "cache_control" not in dict(result.value.safe_metadata)


@pytest.mark.parametrize(
    "headers",
    [
        [("Cache-Control", "max-age=60, Private")],
        [("Set-Cookie", "session=secret-value; Path=/")],
        [("Cache-Control", "x" * 1025)],
        [("Cache-Control", "public\x01")],
    ],
)
async def test_a_response_private_to_its_visitor_is_reported(tmp_path: Path, headers: list[tuple[str, str]]) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [("Content-Type", "text/plain"), *headers], b"text")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path)
    assert result.value is not None
    metadata = dict(result.value.safe_metadata)
    assert metadata["private_response"] is True
    assert all("secret-value" not in str(value) for value in metadata.values())


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("Cache-Control", "max-age=60, public")],
        [("Cache-Control", "no-store")],
        [("Cache-Control", "public, max-age=86400"), ("Set-Cookie", "__cf_bm=secret-value; Path=/")],
    ],
)
async def test_a_response_not_private_reports_so(tmp_path: Path, headers: list[tuple[str, str]]) -> None:
    with plain_fixture_server() as origin:
        origin.routes.responses["/doc"] = (200, [("Content-Type", "text/plain"), *headers], b"text")
        result, _, _ = await _retrieve(_plain(origin.port), f"http://origin.test:{origin.port}/doc", tmp_path)
    assert result.value is not None
    assert dict(result.value.safe_metadata)["private_response"] is False


@pytest.mark.gate("R-G20")
async def test_retries_come_from_the_calls_shared_retry_budget(tmp_path: Path) -> None:
    """Two retrievals of one call share its retries (AD-412): the first takes the only one, the second gets none."""
    with plain_fixture_server() as origin:
        for path in ("/one", "/two"):
            _in_turn(origin, path, [(503, [], b"busy"), (200, [("Content-Type", "text/plain")], b"the page")])
        provider = _plain(origin.port)
        results = []
        async with RequestStaging(max_temp_bytes=128 * MIB, root=tmp_path) as staging:
            with budget(retries=1) as handle:
                for path in ("/one", "/two"):
                    request = RetrievalRequest(url=f"http://origin.test:{origin.port}{path}", freshness="default")
                    results.append(await provider.retrieve(request, context(staging, handle, max_retries=2)))
    first, second = results
    assert _retried(first) == ["retried:1"]
    assert first.value is not None
    assert first.value.http_status == 200
    assert second.value is not None
    assert second.value.http_status == 503
    assert _retried(second) == []


def test_a_budgets_retries_are_taken_once_and_given_back() -> None:
    shared = InvocationBudget(deadline=time.monotonic() + 60, download_bytes=1, output_bytes=1, retries=1)
    assert shared.take_retry() is True
    assert shared.take_retry() is False
    shared.return_retry()
    assert shared.take_retry() is True
    assert InvocationBudget(deadline=time.monotonic() + 60, download_bytes=1, output_bytes=1).take_retry() is True


@pytest.mark.gate("R-G20")
async def test_an_attempt_in_flight_does_not_hold_the_calls_retry(tmp_path: Path) -> None:
    """A retry is taken only when an attempt retries: an item still in flight, which will not need one, does not
    keep the call's only retry from another item that does."""
    released = threading.Event()
    with plain_fixture_server() as origin:

        def slow(full_path: str) -> Any:
            released.wait(10)  # answers only once the other item has finished
            return 200, [("Content-Type", "text/plain")], 4, [b"slow"]

        origin.routes.generated["/slow"] = slow
        _in_turn(origin, "/flaky", [(503, [], b"busy"), (200, [("Content-Type", "text/plain")], b"the page")])
        provider = _plain(origin.port)
        async with RequestStaging(max_temp_bytes=128 * MIB, root=tmp_path) as staging:
            with budget(retries=1) as handle:

                async def fetch(path: str) -> ProviderResult[RetrievalResult]:
                    request = RetrievalRequest(url=f"http://origin.test:{origin.port}{path}", freshness="default")
                    try:
                        return await provider.retrieve(request, context(staging, handle, max_retries=2))
                    finally:
                        if path == "/flaky":
                            released.set()

                slow_result, flaky = await asyncio.gather(fetch("/slow"), fetch("/flaky"))
    assert slow_result.outcome == "completed"
    assert _retried(flaky) == ["retried:1"]
    assert flaky.value is not None
    assert flaky.value.http_status == 200


async def test_a_retry_that_never_runs_is_given_back_to_the_call(tmp_path: Path) -> None:
    """A 503 takes the call's retry, then the origin is held past the deadline: no attempt uses the retry, so the
    call's next request has it."""
    gate = _Gate(HoldAdmission(True), HoldAdmission(False, retry_after_ms=60_000))
    with plain_fixture_server() as origin:
        _in_turn(origin, "/held", [(503, [], b"busy")])
        _in_turn(origin, "/next", [(503, [], b"busy"), (200, [("Content-Type", "text/plain")], b"the page")])
        provider = _plain(origin.port)
        async with RequestStaging(max_temp_bytes=128 * MIB, root=tmp_path) as staging:
            with budget(retries=1) as handle:
                held = await provider.retrieve(
                    RetrievalRequest(url=f"http://origin.test:{origin.port}/held", freshness="default"),
                    context(staging, handle, origin_gate=gate, max_retries=2),
                )
                after = await provider.retrieve(
                    RetrievalRequest(url=f"http://origin.test:{origin.port}/next", freshness="default"),
                    context(staging, handle, max_retries=2),
                )
    assert [issue.code for issue in held.issues][:1] == ["rate_limited"]
    assert after.value is not None
    assert after.value.http_status == 200
    assert _retried(after) == ["retried:1"]
