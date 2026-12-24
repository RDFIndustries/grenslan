"""The direct HTTP(S) retrieval provider (PC-019): one URL's original bytes, as served.

Each call uses a fresh ``OutboundClient`` on the instance's retrieval network
scope, so no connection, cookie or other state passes between requests. The
body is streamed into the request's staging through ``context.resources``;
it is never held whole in memory. The original is the decoded entity: gzip
and deflate are requested (or ``identity`` when decoding is off), whatever
coding the response actually uses is decoded and recorded, and an
unsupported or invalid coding fails instead of passing on bytes under a
false description.

A retrieval is ``complete`` only when the body ended cleanly, matched any
declared ``Content-Length`` and stayed within the download, expansion and
temporary-storage limits. Anything else is a failed retrieval with no
original, and the partly staged bytes are deleted. Authentication
challenges, proxy authentication, access refusals and rate limits (401, 403,
407 and 429) carry no original either; when the request asks for it, a prefix
of their body is kept in memory for challenge detection only (PC-067).

A connection that failed before any response, and a response with a
transient status (408, 425, 429, 500, 502, 503 or 504), is retried within
the deadline and the instance's ``max_retries``, after a jittered backoff or
the response's Retry-After. A retry is made only when, after its pause, at
least as long as the attempt it repeats (and never under 250 ms) is left
before the deadline; otherwise the response is answered as it stands.
Before retrying a response, the provider reads a prefix of its body into
memory and never retries one whose headers or prefix carry a challenge
marker. A retried response stages nothing; its bytes are still charged to
the download allowance. A retry restarts from the requested URL, so
redirects and the network scope apply again.

Given the core's origin gate (``context.origin_gate``), the provider asks it
before every attempt whether the requested URL's origin is held (TC-062,
PC-067). It waits when the gate waits and records ``origin_hold_waited``;
when the hold outlasts the deadline less the reserve, it sends nothing and
answers ``rate_limited`` without a value. For a 429 or 503 with a usable
Retry-After that it is about to retry, it holds the origin of that response's
URL after redirects; the hold for the response it answers is the core's.

The provider sends no credentials. Diagnostics carry the URL with its
userinfo removed and its query values redacted, and never headers, cookies
or bodies.
"""

from __future__ import annotations

import dataclasses
import errno
import logging
import re
import ssl
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio

from grenslan import __version__
from grenslan.config.secrets import SecretUnavailable
from grenslan.network.backend import Resolver
from grenslan.network.client import OutboundClient, OutboundError, ResponseHead, StreamedResponse, outbound_ssl_context
from grenslan.network.errors import FailureKind
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    CapabilityDeclaration,
    Health,
    Issue,
    IssueCode,
    LifecycleContext,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    RetrievalRequest,
    RetrievalResult,
    Scalar,
    StagedResource,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings
from grenslan.retrieval.cache_control import is_private_response
from grenslan.retrieval.challenges import (
    CHALLENGE_SIGNAL_HEADERS,
    body_may_hold_markers,
    detect_challenge,
    is_signal_header_value,
)
from grenslan.retrieval.holds import ORIGIN_HOLD_MESSAGE, ORIGIN_HOLD_WAITED
from grenslan.retrieval.staging import StagingLimit
from grenslan.retrieval.status import (
    DEFAULT_INSPECT_BYTES,
    HOLD_STATUSES,
    MIN_RETRY_RESERVE_S,
    REFUSED_BODY_STATUSES,
    RETRYABLE_STATUSES,
    http_status_issue,
    parse_retry_after_ms,
    retried_condition,
    retry_delay_s,
)
from grenslan.service.execution import LEDGER

__all__ = ["IMPLEMENTATION_ID", "DirectHttpProvider", "create", "implementation", "redact_url"]

IMPLEMENTATION_ID = "direct-http"
MANIFEST = Path(__file__).with_name("http.manifest.json")
USER_AGENT = f"grenslan/{__version__}"
SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
KNOWN_LIMITATIONS = (
    "No outbound credentials: sources that require a login are not retrieved.",
    "Originals are request-local until resource publication is available.",
)

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decode_content": {"type": "boolean"},
        "max_expansion_ratio": {"type": "number", "minimum": 1},
        # A private CA in the secrets directory, trusted in addition to the public roots (PC-019).
        "private_ca_ref": {"type": "string", "pattern": "^[a-z][a-z0-9_.-]{0,127}$"},
    },
}

_logger = logging.getLogger(__name__)

# Statuses whose body is not an original: no content, a confirmation, or a refusal.
_NO_ORIGINAL = frozenset({204, 304}) | REFUSED_BODY_STATUSES
_FAILURES: dict[FailureKind, tuple[IssueCode, str]] = {
    "denied": ("invalid_request", "the destination is not permitted by the network scope"),
    "unresolved": ("network_error", "the destination's name could not be resolved"),
    "connect": ("network_error", "the connection could not be established"),
    "tls": ("network_error", "TLS verification failed"),
    "protocol": ("network_error", "the source's response could not be read"),
    "timeout": ("timeout", "the retrieval did not complete before its deadline"),
    "redirect_limit": ("retrieval_failed", "the redirect limit was reached"),
    "too_large": ("retrieval_failed", "the body exceeds the download limit"),
    "expansion": ("retrieval_failed", "the decoded body exceeds the expansion limit"),
    "encoding": ("retrieval_failed", "the body's content coding is unsupported or invalid"),
    "incomplete": ("retrieval_failed", "the body ended before it was complete"),
    "budget": ("resource_limit", "the request's download budget is exhausted"),
}
_RETRIED_BEFORE_A_RESPONSE: frozenset[FailureKind] = frozenset({"connect", "timeout"})
_METADATA_TEXT_LIMIT = 1024
_SIGNAL_HEADER_LIMIT = 256
_MEDIA_TYPE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def redact_url(url: str) -> str:
    """``url`` for diagnostics: no userinfo or fragment, and every query value replaced by ``redacted``."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "<invalid URL>"
    host = parts.hostname
    if not parts.scheme or not host:
        return "<invalid URL>"
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    redacted = f"{parts.scheme}://{netloc}{parts.path}"
    if parts.query:
        pieces = []
        for piece in parts.query.split("&"):
            name, separator, _ = piece.partition("=")
            pieces.append(f"{name}=redacted" if separator else name)
        redacted += "?" + "&".join(pieces)
    return redacted


def _has_userinfo(url: str) -> bool:
    try:
        return "@" in urlsplit(url).netloc
    except ValueError:
        return False


def _text(value: str | None) -> str | None:
    if value is None or len(value) > _METADATA_TEXT_LIMIT or _CONTROL.search(value):
        return None
    return value


def _declared_length(head: ResponseHead) -> int | None:
    value = head.header("content-length")
    if value is None or not value.strip().isdigit():
        return None
    return int(value)


def _media_type(head: ResponseHead) -> str:
    value = (head.header("content-type") or "").split(";", 1)[0].strip().lower()
    return value if _MEDIA_TYPE.fullmatch(value) else "application/octet-stream"


def _header_map(head: ResponseHead) -> dict[str, str]:
    """The head's headers by lowercase name; a repeated header keeps its first value, as ``header`` does."""
    headers: dict[str, str] = {}
    for name, value in head.headers:
        headers.setdefault(name.lower(), value)
    return headers


def _retry_after_ms(head: ResponseHead) -> int | None:
    return parse_retry_after_ms(_header_map(head), now=datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class _Body:
    """What one response's body became: a staged original, an in-memory prefix, or a pause before a retry."""

    original: StagedResource | None = None
    prefix: bytes | None = None
    retry_in_s: float | None = None


async def _read_prefix(chunks: AsyncIterator[bytes], size: int, *, tolerant: bool) -> tuple[bytes, bool]:
    """Read at least ``size`` decoded bytes, or the whole body when it is shorter.

    Returns every byte read, which may run past ``size`` by part of one chunk,
    and whether the read ended without a transfer error. With ``tolerant``, a
    transfer error ends the read and keeps what arrived; otherwise it is raised.
    """
    read = bytearray()
    try:
        async for chunk in chunks:
            read += chunk
            if len(read) >= size:
                break
    except OutboundError:
        if not tolerant:
            raise
        return bytes(read), False
    return bytes(read), True


def _fitting_pause(attempt: int, retry_after_ms: int | None, deadline: float, started: float) -> float | None:
    """The pause before retry ``attempt``, or None when no retry fits before ``deadline``.

    A retry must leave time for its attempt after the pause: the longer of
    ``MIN_RETRY_RESERVE_S`` and the time the attempt it repeats has taken
    since ``started``. Without that room the current response is the answer,
    rather than an attempt the deadline would cut with nothing to answer.
    """
    now = time.monotonic()
    left = deadline - now
    reserve = max(MIN_RETRY_RESERVE_S, now - started)
    pause = retry_delay_s(attempt, retry_after_ms=retry_after_ms, remaining_s=left, reserve_s=reserve)
    if pause is None or left - pause < reserve:
        return None
    return pause


def _signal_header(head: ResponseHead, name: str) -> str | None:
    """The value of header ``name`` that the provider reports to the core.

    Of a repeated header, that is the first value that carries a challenge
    marker, else the first value, so the core sees a marker that any value
    carries, as ``_marked`` does.
    """
    values = [value for key, value in head.headers if key.lower() == name]
    marked = (value for value in values if detect_challenge({name: value}, None, limit=0))
    return next(marked, values[0] if values else None)


def _marked(head: ResponseHead, prefix: bytes, size: int) -> bool:
    """Whether any header line, every value of a repeated header included, or the prefix carries a challenge marker.

    The prefix is read only when the body may hold markers (``body_may_hold_markers``), judged on the
    Content-Type as it is reported (``_text``), so the core, which sees only the reported value, decides alike.
    """
    if any(detect_challenge({name: value}, None, limit=0) for name, value in head.headers):
        return True
    if not body_may_hold_markers(_text(head.header("content-type"))):
        return False
    return bool(detect_challenge({}, prefix, limit=size))


def _cut_short(request: RetrievalRequest) -> None:
    _logger.info("direct retrieval of %s: the refused body's inspection prefix was cut short", redact_url(request.url))


async def _replayed(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    if first:
        yield first
    async for chunk in rest:
        yield chunk


def _failed(outcome: Outcome, code: IssueCode, message: str, **issue: Any) -> ProviderResult[RetrievalResult]:
    return ProviderResult(outcome=outcome, value=None, issues=(Issue(code=code, message=message, **issue),))


class DirectHttpProvider:
    """A ``RetrievalProvider`` for ``retrieval.http`` over one retrieval network scope."""

    def __init__(
        self,
        policy: NetworkPolicy,
        *,
        decode: bool = True,
        max_ratio: float | None = None,
        resolver: Resolver,
        ssl_context: ssl.SSLContext | None = None,
        private_ca: Callable[[], str] | None = None,
    ) -> None:
        """``private_ca`` reads an approved private CA bundle, trusted in addition to the public roots from
        ``initialize`` on (PC-019); until then, or when it cannot be read, the provider retrieves nothing."""
        if not policy.retrieval:
            raise ValueError("the direct retrieval provider requires a retrieval network scope")
        if ssl_context is not None and private_ca is not None:
            raise ValueError("a private CA is read into the provider's own context; pass one or the other")
        self._policy = policy
        self._decode = decode
        self._max_ratio = max_ratio
        self._resolver = resolver
        self._ssl_context = ssl_context
        self._private_ca = private_ca
        self._trust_problem: Issue | None = (
            None if private_ca is None else Issue("provider_unavailable", "the provider is not initialized")
        )

    # Lifecycle

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="retrieval",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(CapabilityDeclaration(capability="retrieval.http", limitations=KNOWN_LIMITATIONS),),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        if self._private_ca is not None:
            try:
                self._ssl_context = outbound_ssl_context(also_trust=self._private_ca())
            except (SecretUnavailable, ssl.SSLError) as error:
                message = error if isinstance(error, SecretUnavailable) else "it holds no usable CA certificate"
                self._trust_problem = Issue("provider_unavailable", f"the private CA cannot be used: {message}")
                health = Health(state="unavailable", issues=(self._trust_problem,))
                return ProviderResult(outcome="failed", value=health, issues=(self._trust_problem,))
            self._trust_problem = None
        return ProviderResult(outcome="completed", value=Health(state="ready"))

    async def health(self, context: LifecycleContext) -> Health:
        if self._trust_problem is not None:
            return Health(state="unavailable", issues=(self._trust_problem,))
        return Health(state="ready")

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    # Retrieval

    async def retrieve(
        self, request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        if self._trust_problem is not None:
            return ProviderResult(outcome="failed", value=None, issues=(self._trust_problem,))
        refusal = self._refusal(request)
        if refusal is not None:
            _logger.info("direct retrieval of %s refused: %s", redact_url(request.url), refusal.issues[0].code)
            return refusal
        if context.cancellation.requested():
            return _failed("cancelled", "cancelled", "the retrieval was canceled")
        result: ProviderResult[RetrievalResult] | None = None
        async with anyio.create_task_group() as group:

            async def watch() -> None:
                await context.cancellation.wait()
                group.cancel_scope.cancel()

            group.start_soon(watch)
            result = await self._attempts(request, context)
            group.cancel_scope.cancel()
        if result is None:
            _logger.info("direct retrieval of %s canceled", redact_url(request.url))
            return _failed("cancelled", "cancelled", "the retrieval was canceled")
        return result

    def _refusal(self, request: RetrievalRequest) -> ProviderResult[RetrievalResult] | None:
        if request.freshness == "cache_only":
            return _failed(
                "failed", "unsupported_capability", "the direct retrieval provider does not serve cached copies"
            )
        if request.request_profile is not None:
            return _failed("failed", "unsupported_capability", "the direct retrieval provider has no request profiles")
        if _has_userinfo(request.url):
            return _failed("failed", "invalid_request", "the URL must not carry user information")
        for value in (request.conditional_etag, request.conditional_modified_since):
            if value is not None and _CONTROL.search(value):
                return _failed("failed", "invalid_request", "a conditional request value contains control characters")
        return None

    def _headers(self, request: RetrievalRequest) -> list[tuple[str, str]]:
        headers = [("User-Agent", USER_AGENT)]
        if request.conditional_etag is not None:
            headers.append(("If-None-Match", request.conditional_etag))
        if request.conditional_modified_since is not None:
            headers.append(("If-Modified-Since", request.conditional_modified_since))
        if request.freshness in ("revalidate", "fresh_independent"):
            headers.append(("Cache-Control", "no-cache"))
        return headers

    async def _attempts(
        self, request: RetrievalRequest, context: ProviderExecutionContext
    ) -> ProviderResult[RetrievalResult]:
        gate = context.origin_gate
        retries = 0
        waited = False
        reserve = MIN_RETRY_RESERVE_S
        # A retry taken for a pause is given back when no attempt follows it: the call's other requests may use it.
        unused = False

        def give_back() -> None:
            nonlocal unused
            if unused:
                LEDGER.return_retry(context.budget_handle)
                unused = False

        while True:
            if context.deadline_monotonic - time.monotonic() <= 0:
                give_back()
                return _failed("timed_out", "timeout", _FAILURES["timeout"][1], retryable=True)
            if gate is not None:
                admission = await gate.admit(
                    request.url, deadline_monotonic=context.deadline_monotonic, reserve_s=reserve
                )
                if not admission.admitted:
                    _logger.info("direct retrieval of %s: the origin is held", redact_url(request.url))
                    give_back()
                    return _failed(
                        "failed",
                        "rate_limited",
                        ORIGIN_HOLD_MESSAGE,
                        retryable=True,
                        retry_after_ms=admission.retry_after_ms,
                    )
                waited = waited or admission.waited
            started = time.monotonic()
            remaining = context.deadline_monotonic - started
            if remaining <= 0:
                give_back()
                return _failed("timed_out", "timeout", _FAILURES["timeout"][1], retryable=True)
            unused = False
            may_retry = retries < context.limits.max_retries
            answer = await self._once(request, context, remaining, attempt=retries, may_retry=may_retry)
            if not isinstance(answer, float):
                return _with_conditions(answer, retries, waited=waited)
            pause = answer
            reserve = max(MIN_RETRY_RESERVE_S, time.monotonic() - started)
            _logger.debug("direct retrieval of %s: retry %d in %.3f s", redact_url(request.url), retries + 1, pause)
            retries += 1
            unused = True
            with anyio.move_on_after(context.deadline_monotonic - time.monotonic()):
                await anyio.sleep(pause)

    async def _once(
        self,
        request: RetrievalRequest,
        context: ProviderExecutionContext,
        remaining: float,
        *,
        attempt: int,
        may_retry: bool,
    ) -> ProviderResult[RetrievalResult] | float:
        """One attempt: its result, or the pause in seconds before the attempt is retried.

        A retry is taken from the call's shared retries (AD-412) only once this attempt has decided to retry; when
        none is left, the attempt's own answer stands.
        """
        started = time.monotonic()

        def take_retry() -> bool:
            return LEDGER.take_retry(context.budget_handle)

        heads: list[ResponseHead] = []

        async def stage(head: ResponseHead, chunks: AsyncIterator[bytes]) -> _Body:
            heads.append(head)
            status = head.status
            refused = status in REFUSED_BODY_STATUSES
            wanted = request.inspect_refused_bytes
            retry_after = _retry_after_ms(head)
            deadline = context.deadline_monotonic
            if (
                may_retry
                and status in RETRYABLE_STATUSES
                and _fitting_pause(attempt, retry_after, deadline, started) is not None
            ):
                size = wanted if wanted is not None else DEFAULT_INSPECT_BYTES
                read, clean = await _read_prefix(chunks, size, tolerant=refused)
                if not clean:
                    _cut_short(request)
                elif not _marked(head, read, size):
                    # The read took time: the pause must still end before the deadline.
                    pause = _fitting_pause(attempt, retry_after, deadline, started)
                    if pause is not None and take_retry():
                        gate = context.origin_gate
                        if gate is not None and retry_after is not None and status in HOLD_STATUSES:
                            # The pause already waits the time asked for, so this hold does not delay the retry.
                            gate.hold(head.url, retry_after)
                        return _Body(retry_in_s=pause)
                if not refused:
                    staged = await context.resources.stage(_replayed(read, chunks), _media_type(head))
                    return _Body(original=staged)
                return _Body(prefix=None if wanted is None else read[:wanted])
            if refused and wanted is not None:
                read, clean = await _read_prefix(chunks, wanted, tolerant=True)
                if not clean:
                    _cut_short(request)
                return _Body(prefix=read[:wanted])
            if status in _NO_ORIGINAL:
                return _Body()
            return _Body(original=await context.resources.stage(chunks, _media_type(head)))

        limits = context.limits
        try:
            async with OutboundClient(
                self._policy,
                resolver=self._resolver,
                ssl_context=self._ssl_context,
                max_redirects=limits.max_redirects,
                max_connections=1,
            ) as client:
                streamed = await client.stream_to(
                    "GET",
                    request.url,
                    stage,
                    timeout=remaining,
                    max_bytes=limits.max_download_bytes,
                    max_decoded_bytes=limits.max_expansion_bytes,
                    decode=self._decode,
                    max_ratio=self._max_ratio,
                    headers=self._headers(request),
                    budget_handle=context.budget_handle,
                )
        except OutboundError as error:
            head = error.head or (heads[-1] if heads else None)
            if may_retry and error.kind in _RETRIED_BEFORE_A_RESPONSE and head is None:
                pause = _fitting_pause(attempt, None, context.deadline_monotonic, started)
                if pause is not None and take_retry():
                    return pause
            return self._transfer_failure(request, error.kind, head)
        except StagingLimit:
            _logger.info("direct retrieval of %s failed: temporary storage limit", redact_url(request.url))
            issue = Issue(code="retrieval_failed", message="the body exceeds the temporary storage limit")
            value = self._value(request, heads[-1], complete=False) if heads else None
            return ProviderResult(outcome="failed", value=value, issues=(issue,))
        except OSError as error:
            # Staging could not write the original, as when the temporary file system is full.
            _logger.warning("direct retrieval of %s failed: staging error %s", redact_url(request.url), error.errno)
            full = error.errno in (errno.ENOSPC, errno.EDQUOT)
            code: IssueCode = "resource_limit" if full else "retrieval_failed"
            message = "temporary storage is full" if full else "the original could not be staged"
            value = self._value(request, heads[-1], complete=False) if heads else None
            return ProviderResult(outcome="failed", value=value, issues=(Issue(code=code, message=message),))
        if streamed.value.retry_in_s is not None:
            return streamed.value.retry_in_s
        return self._answer(request, streamed)

    def _transfer_failure(
        self, request: RetrievalRequest, kind: FailureKind, head: ResponseHead | None
    ) -> ProviderResult[RetrievalResult]:
        _logger.info("direct retrieval of %s failed: %s", redact_url(request.url), kind)
        code, message = _FAILURES[kind]
        if kind == "denied" and head is not None:
            # The request was permitted; the source redirected it somewhere the scope forbids.
            code, message = "retrieval_failed", "the source redirected to a destination the network scope forbids"
        retryable = (code == "network_error" and kind != "tls" and head is None) or kind == "timeout"
        value = None if head is None else self._value(request, head, complete=False)
        outcome: Outcome = "timed_out" if kind == "timeout" else "failed"
        return ProviderResult(
            outcome=outcome, value=value, issues=(Issue(code=code, message=message, retryable=retryable),)
        )

    def _answer(self, request: RetrievalRequest, streamed: StreamedResponse[_Body]) -> ProviderResult[RetrievalResult]:
        head = streamed.head
        status = head.status
        conditional = request.conditional_etag is not None or request.conditional_modified_since is not None
        _logger.debug("direct retrieval of %s: status %d", redact_url(request.url), status)
        if status == 304:
            if conditional:
                value = self._value(request, head, complete=True, not_modified=True, streamed=streamed)
                return ProviderResult(outcome="completed", value=value)
            issue = Issue(
                code="retrieval_failed", message="the source answered not-modified to an unconditional request"
            )
            return ProviderResult(outcome="failed", value=self._value(request, head, complete=False), issues=(issue,))
        if status in REFUSED_BODY_STATUSES:
            value = self._value(request, head, complete=False, inspection_prefix=streamed.value.prefix)
            refusal = http_status_issue(status, retry_after_ms=value.retry_after_ms)
            if refusal is None:
                raise RuntimeError(f"HTTP {status} is a refused status without a status issue")
            return ProviderResult(outcome="failed", value=value, issues=(refusal,))
        value = self._value(request, head, complete=True, original=streamed.value.original, streamed=streamed)
        return ProviderResult(outcome="completed", value=value)

    def _value(
        self,
        request: RetrievalRequest,
        head: ResponseHead,
        *,
        complete: bool,
        original: StagedResource | None = None,
        not_modified: bool = False,
        streamed: StreamedResponse[Any] | None = None,
        inspection_prefix: bytes | None = None,
    ) -> RetrievalResult:
        metadata: list[tuple[str, Scalar]] = []
        length = _declared_length(head)
        if length is not None:
            metadata.append(("content_length", length))
        conditions: tuple[str, ...] = ()
        if streamed is not None and original is not None:
            # The coding describes a body; an answer with no stored body has none to describe.
            coding = _text(streamed.content_encoding)
            if coding is not None:
                metadata.append(("content_encoding", coding))
                metadata.append(("encoding_requested", streamed.encoding_requested))
                if not streamed.encoding_requested:
                    conditions = ("unrequested_encoding",)
            metadata.append(("encoded_bytes", streamed.encoded_bytes))
            metadata.append(("decoded_bytes", streamed.decoded_bytes))
        for name, header in (("etag", "etag"), ("last_modified", "last-modified")):
            text = _text(head.header(header))
            if text is not None:
                metadata.append((name, text))
        cache_control = ", ".join(value for key, value in head.headers if key.lower() == "cache-control")
        if cache_control and is_signal_header_value(cache_control):
            metadata.append(("cache_control", cache_control))
        metadata.append(("private_response", is_private_response(head.headers)))
        for header in (*sorted(CHALLENGE_SIGNAL_HEADERS), "server"):
            name = header.replace("-", "_")
            text = _text(_signal_header(head, header))
            if text is not None and len(text) <= _SIGNAL_HEADER_LIMIT:
                metadata.append((name, text))
        metadata.append(("route", "http"))
        return RetrievalResult(
            requested_url=request.url,
            final_url=head.url,
            observed_at=head.observed_at,
            http_status=head.status,
            complete=complete,
            redirects=head.redirects,
            reported_media_type=_text(head.header("content-type")),
            safe_metadata=tuple(metadata),
            original=original,
            not_modified=not_modified,
            retrieval_conditions=conditions,
            inspection_prefix=inspection_prefix,
            retry_after_ms=_retry_after_ms(head),
        )


def _with_conditions(
    result: ProviderResult[RetrievalResult], retries: int, *, waited: bool
) -> ProviderResult[RetrievalResult]:
    """``result`` with ``retried:<n>`` after retries, then ``origin_hold_waited`` when an attempt waited for a hold."""
    added = ((retried_condition(retries),) if retries >= 1 else ()) + ((ORIGIN_HOLD_WAITED,) if waited else ())
    if not added or result.value is None:
        return result
    value = dataclasses.replace(result.value, retrieval_conditions=(*result.value.retrieval_conditions, *added))
    return dataclasses.replace(result, value=value)


def create(instance: InstanceSettings) -> DirectHttpProvider:
    if instance.secret is not None or "credential_ref" in instance.settings:
        raise ConfigurationProblem("/credential_ref", "the direct retrieval provider does not send credentials")
    if "endpoint" in instance.settings:
        raise ConfigurationProblem("/endpoint", "the direct retrieval provider has no endpoint")
    if instance.network_scope is None:
        raise ConfigurationProblem("/network_scope", "a network scope admitting the sources to retrieve is required")
    disclosure = instance.disclosure_scope
    if disclosure is None or not disclosure["allow_external"]:
        raise ConfigurationProblem("/disclosure_scope", "must allow requests to external destinations")
    adapter = instance.settings.get("adapter_settings", {})
    ratio = adapter.get("max_expansion_ratio")
    return DirectHttpProvider(
        NetworkPolicy.from_scope(instance.network_scope, retrieval=True),
        decode=bool(adapter.get("decode_content", True)),
        max_ratio=None if ratio is None else float(ratio),
        resolver=instance.resolver,
        private_ca=instance.private_ca,
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="retrieval",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
