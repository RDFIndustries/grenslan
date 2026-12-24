"""The outbound HTTP client providers use for every request to an external destination.

Requests are checked against the provider's network scope before sending and
again where each connection is opened (``backend.PolicyBackend``). Redirects
are followed here, not by the transport, so each hop is checked. A credential
is attached only while the request stays at the credential's origin; once a
redirect leaves that origin it is never sent again in the same request. Proxy
environment variables are not consulted. TLS verification cannot be turned
off. The response body, the number of redirects and the total time are
bounded.

``request`` returns a whole, bounded body. ``stream_to`` hands the final
response head and its decoded body, chunk by chunk, to a sink, so a large
original is never held in memory; it asks for ``gzip, deflate`` (or
``identity``), decodes whatever coding the response actually uses, and
reports an incomplete, oversized or over-expanded body as a failure.
"""

from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import TypeVar
from urllib.parse import urljoin, urlsplit

import anyio
import httpcore2

from grenslan.network.backend import PolicyBackend, Resolver
from grenslan.network.errors import DestinationDenied, OutboundError, OutboundTlsUnavailable
from grenslan.network.policy import NetworkPolicy, parse_origin
from grenslan.network.stream import Decoder, ResponseHead, StreamedResponse, content_coding
from grenslan.service.execution import LEDGER, BudgetExhausted

__all__ = [
    "OUTBOUND_GROUPS",
    "Credential",
    "OutboundClient",
    "OutboundError",
    "OutboundResponse",
    "ResponseHead",
    "StreamedResponse",
    "outbound_ssl_context",
]

# httpcore2 traces each response's headers, cookies included, at DEBUG. Unless its logger already has a level of
# its own, it is held at INFO so that a service-wide DEBUG level never records them; an operator who sets that
# logger's level, before or after this module loads, has chosen otherwise.
_TRANSPORT_LOGGER = logging.getLogger("httpcore2")
if _TRANSPORT_LOGGER.level == logging.NOTSET:
    _TRANSPORT_LOGGER.setLevel(logging.INFO)

REDIRECT_BODY_BYTES = 64 * 1024
"""At most this much of a redirect's body is read, so that its connection can be reused. A longer body is
abandoned unread and its connection closed; a redirect's body is never returned."""

T = TypeVar("T")
R = TypeVar("R")
Sink = Callable[[ResponseHead, AsyncIterator[bytes]], Awaitable[T]]
_Final = Callable[[httpcore2.Response, ResponseHead], Awaitable[R]]
_TRANSPORT_ERRORS = (httpcore2.NetworkError, httpcore2.ProtocolError, httpcore2.TimeoutException, ssl.SSLError)

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# Header names that carry credentials. They may only be supplied as a Credential.
CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
BODY_HEADERS = frozenset({"content-type", "content-length", "content-encoding", "transfer-encoding"})
DEFAULT_MAX_RESPONSE_BYTES = 16 * 1024 * 1024


OUTBOUND_GROUPS = "*X25519MLKEM768:SecP256r1MLKEM768:SecP384r1MLKEM1024:*X25519:secp256r1:secp384r1"
"""Key-exchange groups offered on outbound connections, hybrid post-quantum first.

The ``*`` marks the groups that get a key share in the first flight, so a
server that supports only the classical X25519 completes without a
HelloRetryRequest while a hybrid server still selects the hybrid group.
"""


def outbound_ssl_context(
    ca_file: str | None = None, *, ca_data: str | None = None, also_trust: str | None = None
) -> ssl.SSLContext:
    """A verifying client context requiring TLS 1.2 or later.

    It offers hybrid post-quantum key exchange first and still accepts a peer
    that supports only classical groups.

    With ``ca_file`` or ``ca_data`` (PEM text) it trusts only that approved
    private CA bundle; otherwise the system trust store, to which
    ``also_trust`` (PEM text) adds an approved private CA bundle.
    """
    if also_trust is not None and (ca_file is not None or ca_data is not None):
        raise ValueError("also_trust adds to the system trust store; it cannot be combined with ca_file or ca_data")
    context = ssl.create_default_context(cafile=ca_file, cadata=ca_data)
    if also_trust is not None:
        context.load_verify_locations(cadata=also_trust)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.set_groups(OUTBOUND_GROUPS)
    except ssl.SSLError, ValueError:
        raise OutboundTlsUnavailable(
            f"the TLS library ({ssl.OPENSSL_VERSION}) cannot offer a hybrid post-quantum key exchange"
        ) from None
    return context


class Credential:
    """Headers that authenticate to one origin, such as ``https://api.example.org``."""

    __slots__ = ("headers", "origin")

    def __init__(self, origin: str, headers: Sequence[tuple[str, str]]) -> None:
        parts = urlsplit(origin)
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("a credential origin must be an origin: scheme, host and optional port only")
        try:
            self.origin = parse_origin(origin)
        except DestinationDenied as error:
            raise ValueError(f"invalid credential origin: {error}") from error
        self.headers = tuple(headers)

    def __repr__(self) -> str:
        return f"Credential(origin={self.origin!r}, headers=<{len(self.headers)} redacted>)"


@dataclass(frozen=True, slots=True)
class OutboundResponse:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes
    url: str
    redirects: tuple[str, ...]

    def header(self, name: str) -> str | None:
        name = name.lower()
        return next((value for key, value in self.headers if key.lower() == name), None)


def _observed_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _charge(budget_handle: str | None, n: int) -> None:
    if budget_handle is not None:
        try:
            LEDGER.charge(budget_handle, n)
        except BudgetExhausted:
            raise OutboundError("budget", "the request's download budget is exhausted") from None


def _declared_length(head: ResponseHead) -> int | None:
    value = head.header("content-length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _classify(error: BaseException) -> OutboundError:
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    for candidate in chain:
        if isinstance(candidate, OutboundError):
            return candidate
    if any(isinstance(candidate, ssl.SSLError) for candidate in chain):
        return OutboundError("tls", "TLS verification or negotiation failed")
    if isinstance(error, httpcore2.TimeoutException):
        return OutboundError("timeout", "the destination did not respond in time")
    if isinstance(error, httpcore2.ConnectError):
        return OutboundError("connect", "the connection could not be established")
    return OutboundError("protocol", "the destination's response could not be read")


class OutboundClient:
    def __init__(
        self,
        policy: NetworkPolicy,
        *,
        resolver: Resolver,
        ssl_context: ssl.SSLContext | None = None,
        max_redirects: int = 5,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_connections: int = 10,
        backend: PolicyBackend | None = None,
    ) -> None:
        """``backend`` replaces the default ``PolicyBackend(policy, resolver)``; it must enforce ``policy``."""
        if backend is not None:
            if not isinstance(backend, PolicyBackend):
                raise TypeError("the network backend must be a PolicyBackend")
            if backend.policy != policy:
                raise ValueError("the network backend must enforce the client's own policy")
        context = outbound_ssl_context() if ssl_context is None else ssl_context
        if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
            raise ValueError("outbound TLS verification must be enabled")
        if context.minimum_version not in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
            raise ValueError("outbound TLS must require version 1.2 or later")
        self._policy = policy
        self._max_redirects = max_redirects
        self._max_response_bytes = max_response_bytes
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=context,
            network_backend=PolicyBackend(policy, resolver) if backend is None else backend,
            max_connections=max_connections,
            http1=True,
            http2=False,
            retries=0,
        )

    async def __aenter__(self) -> OutboundClient:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._pool.aclose()

    async def request(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Sequence[tuple[str, str]] = (),
        body: bytes | None = None,
        credential: Credential | None = None,
        budget_handle: str | None = None,
    ) -> OutboundResponse:
        """Send a request, following permitted redirects, within ``timeout`` seconds in total.

        With ``budget_handle``, every received byte, including redirect bodies,
        is charged to that invocation budget, and the transfer stops as soon as
        the budget would be exceeded.
        """
        _check_headers(headers)
        limit = self._max_response_bytes

        async def whole(response: httpcore2.Response, head: ResponseHead) -> OutboundResponse:
            content = await _read(response, limit, budget_handle)
            return OutboundResponse(head.status, head.headers, content, head.url, head.redirects)

        try:
            with anyio.fail_after(timeout):
                return await self._follow(
                    method.upper(), url, list(headers), body, credential, budget_handle, limit, whole
                )
        except TimeoutError as error:
            raise OutboundError("timeout", "the request did not complete in time") from error

    async def stream_to(
        self,
        method: str,
        url: str,
        sink: Sink[T],
        *,
        timeout: float,
        max_bytes: int,
        max_decoded_bytes: int,
        decode: bool = True,
        max_ratio: float | None = None,
        headers: Sequence[tuple[str, str]] = (),
        credential: Credential | None = None,
        budget_handle: str | None = None,
    ) -> StreamedResponse[T]:
        """Send a request and hand the final response's decoded body to ``sink``, within ``timeout`` seconds.

        Redirects follow the same rules as ``request``. ``sink`` is called once,
        with the final head and an iterator of decoded chunks; whatever it
        returns becomes ``value``. A sink that does not read the iterator ends
        the transfer. Reading raises ``OutboundError``, carrying the head, when
        the received bytes exceed ``max_bytes`` (``too_large``), the decoded
        bytes exceed ``max_decoded_bytes`` or, past 1 MiB, ``max_ratio`` times
        the received bytes (``expansion``), the coding is unsupported or
        invalid (``encoding``), or the body stops short of its declared
        ``Content-Length`` or is cut off (``incomplete``).
        """
        _check_headers(headers)
        if any(name.lower() == "accept-encoding" for name, _ in headers):
            raise ValueError("Accept-Encoding is chosen by stream_to from decode")
        sent = [*headers, ("Accept-Encoding", "gzip, deflate" if decode else "identity")]
        heads: list[ResponseHead] = []

        async def stream(response: httpcore2.Response, head: ResponseHead) -> StreamedResponse[T]:
            heads.append(head)
            # Repeated header lines are one comma-separated list (RFC 9110 §5.3).
            codings = [value for key, value in head.headers if key.lower() == "content-encoding"]
            raw_coding = ", ".join(codings) if codings else None
            try:
                coding, coding_error = content_coding(raw_coding), None
            except OutboundError as error:
                coding, coding_error = None, error
            decoder = Decoder(coding, max_decoded_bytes=max_decoded_bytes, max_ratio=max_ratio)

            async def chunks() -> AsyncGenerator[bytes]:
                try:
                    if coding_error is not None:
                        raise coding_error
                    declared = _declared_length(head)
                    if declared is not None and declared > max_bytes:
                        raise OutboundError("too_large", f"the response exceeds {max_bytes} bytes")
                    async for chunk in response.aiter_stream():
                        if decoder.encoded + len(chunk) > max_bytes:
                            raise OutboundError("too_large", f"the response exceeds {max_bytes} bytes")
                        _charge(budget_handle, len(chunk))
                        for out in decoder.feed(chunk):
                            yield out
                    if declared is not None and decoder.encoded != declared:
                        raise OutboundError("incomplete", "the body is shorter than its declared length")
                    for out in decoder.finish():
                        yield out
                except OutboundError as error:
                    if error.head is None:
                        error.head = head
                    raise
                except httpcore2.TimeoutException as error:
                    raise OutboundError("timeout", "the body did not arrive in time", head=head) from error
                except _TRANSPORT_ERRORS as error:
                    raise OutboundError("incomplete", "the body was cut off before it ended", head=head) from error

            async with aclosing(chunks()) as body_chunks:
                value = await sink(head, body_chunks)
            used = coding if coding_error is None else (raw_coding or "").strip().lower()
            return StreamedResponse(head, value, used, coding is not None and decode, decoder.encoded, decoder.decoded)

        try:
            with anyio.fail_after(timeout):
                return await self._follow(method.upper(), url, sent, None, credential, budget_handle, max_bytes, stream)
        except TimeoutError as error:
            head = heads[-1] if heads else None
            raise OutboundError("timeout", "the request did not complete in time", head=head) from error

    async def _follow(
        self,
        method: str,
        url: str,
        headers: list[tuple[str, str]],
        body: bytes | None,
        credential: Credential | None,
        budget_handle: str | None,
        limit: int,
        final: _Final[R],
    ) -> R:
        visited: list[str] = []
        redirected: ResponseHead | None = None
        at_credential_origin = credential is not None
        while True:
            try:
                target = self._policy.check_url(url)
                if credential is not None and target.origin != credential.origin:
                    at_credential_origin = False
                sent = list(headers)
                if at_credential_origin and credential is not None:
                    if target.scheme == "http" and not target.allow_private:
                        raise DestinationDenied("credentials are not sent to public plain-http destinations")
                    sent.extend(credential.headers)
            except DestinationDenied as error:
                if redirected is None or error.head is not None:
                    raise
                raise _redirect_denied(redirected, error) from error
            encoded = [(name.encode("latin-1"), value.encode("latin-1")) for name, value in sent]
            try:
                async with self._pool.stream(method, url, headers=encoded, content=body) as response:
                    response_headers = tuple(
                        (key.decode("latin-1"), value.decode("latin-1")) for key, value in response.headers
                    )
                    location = next((value for key, value in response_headers if key.lower() == "location"), None)
                    if response.status not in REDIRECT_STATUSES or location is None:
                        head = ResponseHead(response.status, response_headers, url, tuple(visited), _observed_now())
                        return await final(response, head)
                    await _drain(response, budget_handle)
            except DestinationDenied as error:
                if redirected is None or error.head is not None:
                    raise
                raise _redirect_denied(redirected, error) from error
            except OutboundError:
                raise
            except _TRANSPORT_ERRORS as error:
                raise _classify(error) from error
            if len(visited) >= self._max_redirects:
                raise OutboundError("redirect_limit", f"more than {self._max_redirects} redirects")
            redirected = ResponseHead(response.status, response_headers, url, tuple(visited), _observed_now())
            visited.append(url)
            try:
                url = urljoin(url, location)
                self._policy.check_url(url)
            except DestinationDenied:
                pass  # refused at the top of the next hop, before anything is sent
            except ValueError as error:
                raise OutboundError("protocol", "the redirect location is not a valid URL") from error
            if response.status == 303 or (response.status in (301, 302) and method == "POST"):
                method = "GET" if method != "HEAD" else method
                body = None
                headers = [(name, value) for name, value in headers if name.lower() not in BODY_HEADERS]


def _redirect_denied(redirected: ResponseHead, error: DestinationDenied) -> DestinationDenied:
    """A denial reached by following a redirect, carrying the head of the redirect that pointed there."""
    return DestinationDenied(f"the redirect target is not permitted: {error}", head=redirected)


async def _drain(response: httpcore2.Response, budget_handle: str | None) -> None:
    """Read up to ``REDIRECT_BODY_BYTES`` of a redirect's body, charging what arrives, and discard it."""
    size = 0
    async with aclosing(response.aiter_stream()) as body:
        async for chunk in body:
            _charge(budget_handle, len(chunk))
            size += len(chunk)
            if size >= REDIRECT_BODY_BYTES:
                return


def _check_headers(headers: Sequence[tuple[str, str]]) -> None:
    if any(name.lower() in CREDENTIAL_HEADERS for name, _ in headers):
        raise ValueError("credential headers must be supplied as a Credential")


async def _read(response: httpcore2.Response, limit: int, budget_handle: str | None) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_stream():
        size += len(chunk)
        if size > limit:
            raise OutboundError("too_large", f"the response exceeds {limit} bytes")
        _charge(budget_handle, len(chunk))
        chunks.append(chunk)
    return b"".join(chunks)
