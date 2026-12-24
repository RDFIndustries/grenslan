"""Shared behavior of the specialized discovery adapters (PC-019).

The arXiv, Crossref, PubMed, OpenAlex and GitHub adapters are each a
``SearchProvider`` over one hosted API. What they share lives here:

- **Requests** go through ``OutboundClient`` with the instance's network
  scope, verified TLS, no redirects (an API answer is never a redirect, and
  not following one keeps credentials and request bodies at the configured
  origin) and a response bounded by the instance's ``max_download_bytes``.
- **Pacing.** Each instance sends one request at a time, at least its
  minimum interval apart, which covers the per-second limits and the
  single-connection rule some providers publish. After a provider says it is
  rate limiting, no request is sent until its retry time has passed; until
  then searches fail at once with ``rate_limited`` and the remaining wait.
  A search that could not start its request before its deadline fails with
  ``timeout`` without sending anything.
- **Answers** other than success are reported by class: ``rate_limited``
  (429), ``unauthorized`` (401), ``access_restricted`` (403),
  ``invalid_request`` (400, 422) and ``provider_unavailable`` (anything else),
  never with the provider's response text.
- **Credentials** are read from the secrets directory when the instance
  initializes. A credential that cannot be read leaves the instance
  unavailable.
- **Continuations** are the adapter's own offsets and pages, validated on
  return. A search follows at most ``MAX_OFFSET`` results, which is also the
  most one Grenslan search returns.
- **Health** is ``ready`` once initialized. The hosted APIs are not probed,
  because probes would spend the same rate limits and budgets as searches;
  reachability is reported by each search's issues.

No user, agent or application context is ever sent. The only identifying
header is ``User-Agent: grenslan/<version>``.
"""

from __future__ import annotations

import datetime
import email.utils
import json
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol
from urllib.parse import urlsplit

import anyio

from grenslan import __version__
from grenslan.config.secrets import SecretUnavailable
from grenslan.network.backend import Resolver
from grenslan.network.client import Credential, OutboundClient, outbound_ssl_context
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    CapabilityDeclaration,
    Category,
    ConstraintDisposition,
    Discovery,
    Health,
    Issue,
    IssueCode,
    LifecycleContext,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    SearchRequest,
    SearchResult,
)
from grenslan.providers.registry import ConfigurationProblem, InstanceSettings

MAX_OFFSET = 1000
"""Results one search may follow through an adapter's continuations."""

MAX_PAGE = 100
"""Results requested from a provider in one call."""

MAX_EXCERPT_CHARS = 500
"""Abstract text passed on as a snippet; the provider's full abstract is not copied."""

RATE_LIMIT_PAUSE_SECONDS = 60.0
"""How long to send nothing after a rate-limit answer that gives no retry time."""

USER_AGENT = f"grenslan/{__version__}"
SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes

    def header(self, name: str) -> str | None:
        name = name.lower()
        return next((value for key, value in self.headers if key.lower() == name), None)


@dataclass(frozen=True, slots=True)
class CallScope:
    """What every request of one search shares: its monotonic deadline and its budget handle."""

    deadline: float
    budget_handle: str | None


class ApiFailure(Exception):
    """A search that cannot produce results; carries the issue to report."""

    def __init__(
        self,
        code: IssueCode,
        message: str,
        *,
        retryable: bool = False,
        retry_after_ms: int | None = None,
        outcome: Outcome = "failed",
    ) -> None:
        super().__init__(message)
        self.issue = Issue(code=code, message=message, retryable=retryable, retry_after_ms=retry_after_ms)
        self.outcome: Outcome = outcome


class Fetcher(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Sequence[tuple[str, str]],
        body: bytes | None,
        credential: Credential | None,
        timeout: float,
        budget_handle: str | None = None,
    ) -> Reply: ...


class OutboundFetcher:
    """Requests through outbound enforcement for one instance's network scope."""

    def __init__(self, policy: NetworkPolicy, *, max_bytes: int, resolver: Resolver) -> None:
        self._policy = policy
        self._resolver = resolver
        self._max_bytes = max_bytes
        self._client: OutboundClient | None = None

    async def start(self) -> None:
        await self.stop()  # a start after an earlier one replaces its client
        self._client = OutboundClient(
            self._policy,
            resolver=self._resolver,
            ssl_context=outbound_ssl_context(),
            max_redirects=0,
            max_response_bytes=self._max_bytes,
            max_connections=1,
        )

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Sequence[tuple[str, str]],
        body: bytes | None,
        credential: Credential | None,
        timeout: float,
        budget_handle: str | None = None,
    ) -> Reply:
        if self._client is None:
            raise ApiFailure("provider_unavailable", "the provider is not initialized", retryable=True)
        try:
            response = await self._client.request(
                method,
                url,
                headers=headers,
                body=body,
                credential=credential,
                timeout=timeout,
                budget_handle=budget_handle,
            )
        except OutboundError as error:
            raise _outbound_failure(error) from None
        return Reply(response.status, response.headers, response.body)


def _outbound_failure(error: OutboundError) -> ApiFailure:
    if error.kind == "denied":
        return ApiFailure("access_restricted", "the provider's API is not an approved destination")
    if error.kind == "timeout":
        return ApiFailure("timeout", "the provider did not respond in time", retryable=True, outcome="timed_out")
    if error.kind == "too_large":
        return ApiFailure("resource_limit", "the provider's response is too large")
    if error.kind == "budget":
        return ApiFailure("resource_limit", "the request's download budget is exhausted")
    if error.kind == "tls":
        return ApiFailure("network_error", "TLS verification of the provider failed")
    if error.kind == "redirect_limit":
        return ApiFailure("provider_unavailable", "the provider answered with a redirect, which is not followed")
    return ApiFailure("network_error", f"the provider could not be reached ({error.kind})", retryable=True)


class Pacer:
    """One request at a time, ``interval`` seconds apart, and none before a provider's retry time."""

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.interval = interval
        self._clock = clock
        self._lock = anyio.Lock()
        self._last: float | None = None
        self._blocked_until = 0.0

    def block(self, seconds: float) -> None:
        self._blocked_until = max(self._blocked_until, self._clock() + seconds)

    def _refuse_while_blocked(self) -> None:
        wait = self._blocked_until - self._clock()
        if wait > 0:
            raise ApiFailure(
                "rate_limited",
                "the provider asked for a pause before further requests",
                retryable=True,
                retry_after_ms=int(wait * 1000) + 1,
            )

    @asynccontextmanager
    async def slot(self, deadline: float) -> AsyncIterator[None]:
        self._refuse_while_blocked()
        with anyio.move_on_after(max(0.0, deadline - self._clock())) as waiting:
            await self._lock.acquire()
        if waiting.cancelled_caught:
            raise ApiFailure("timeout", "the provider was busy until the deadline", retryable=True, outcome="timed_out")
        try:
            self._refuse_while_blocked()
            if self._last is not None:
                wait = self._last + self.interval - self._clock()
                if wait > 0:
                    if self._clock() + wait >= deadline:
                        raise ApiFailure(
                            "timeout",
                            "the provider's request pacing does not allow another request before the deadline",
                            retryable=True,
                            outcome="timed_out",
                        )
                    await anyio.sleep(wait)
            self._last = self._clock()
            yield
        finally:
            self._lock.release()


def retry_seconds(reply: Reply, clock: Callable[[], float] = time.time) -> float | None:
    """The wait a ``Retry-After`` header asks for (seconds or an HTTP date), if any."""
    value = reply.header("Retry-After")
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(int(value))
    try:
        moment = email.utils.parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    return max(0.0, moment.timestamp() - clock())


# Values taken from provider responses


def http_url(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 8192 or any(character.isspace() for character in value):
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    return value


def text(value: Any, limit: int | None = None) -> str | None:
    """Printable text with runs of whitespace collapsed; ``None`` when there is none."""
    if not isinstance(value, str):
        return None
    collapsed = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    if not collapsed:
        return None
    if limit is not None and len(collapsed) > limit:
        return collapsed[: limit - 1].rstrip() + "…"
    return collapsed


def iso_date(year: Any, month: Any = None, day: Any = None) -> str | None:
    """``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD`` from numeric parts that form a real date."""
    parts = [part for part in (year, month, day) if part is not None]
    if not parts or not all(isinstance(part, int) and not isinstance(part, bool) for part in parts):
        return None
    try:
        datetime.date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
    except ValueError:
        return None
    return "-".join([f"{parts[0]:04d}", *(f"{part:02d}" for part in parts[1:])])


def request_date(value: str | None) -> datetime.date | None:
    return None if value is None else datetime.date.fromisoformat(value)


# Continuations

_OFFSET = re.compile(r"^o([1-9][0-9]{0,3})$")
_PAGED = re.compile(r"^n([1-9][0-9]{0,2})p([1-9][0-9]{0,3})s([0-9]{1,3})$")


def offset_of(continuation: str | None) -> int:
    """The offset an ``o<offset>`` continuation names (0 for none); raises ``ApiFailure`` if invalid."""
    if continuation is None:
        return 0
    match = _OFFSET.fullmatch(continuation)
    if match is None or int(match.group(1)) >= MAX_OFFSET:
        raise ApiFailure("invalid_request", "the continuation is not valid for this provider")
    return int(match.group(1))


def next_offset(offset: int, returned: int, asked: int, total: int | None) -> str | None:
    following = offset + returned
    if returned < asked or following >= MAX_OFFSET or (total is not None and following >= total):
        return None
    return f"o{following}"


@dataclass(frozen=True, slots=True)
class PagePosition:
    """A page-numbered API: page size, page number and results of that page already passed on."""

    size: int
    page: int
    skip: int

    @property
    def base(self) -> int:
        return (self.page - 1) * self.size


def page_of(continuation: str | None, max_results: int) -> PagePosition:
    if continuation is None:
        return PagePosition(min(max_results, MAX_PAGE), 1, 0)
    match = _PAGED.fullmatch(continuation)
    if match is None:
        raise ApiFailure("invalid_request", "the continuation is not valid for this provider")
    position = PagePosition(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if position.size > MAX_PAGE or position.skip >= position.size or position.base + position.skip >= MAX_OFFSET:
        raise ApiFailure("invalid_request", "the continuation is not valid for this provider")
    return position


def take_page(
    position: PagePosition, raw: Sequence[Any], max_results: int, total: int | None
) -> tuple[list[tuple[int, Any]], str | None]:
    """The (rank, item) pairs to interpret from a page, and the continuation after them."""
    available = list(enumerate(raw, start=1))[position.skip :]
    chosen = [(position.base + index, item) for index, item in available[:max_results]]
    consumed = position.skip + len(chosen)
    if len(chosen) < len(available):
        following = PagePosition(position.size, position.page, consumed)
    elif len(raw) >= position.size:
        following = PagePosition(position.size, position.page + 1, 0)
    else:
        return chosen, None
    if following.base + following.skip >= MAX_OFFSET or (
        total is not None and following.base + following.skip >= total
    ):
        return chosen, None
    return chosen, f"n{following.size}p{following.page}s{following.skip}"


# Configuration


def origin_of(base: str) -> str:
    """The scheme, host and port of a base URL, to which a credential is bound."""
    parts = urlsplit(base)
    return f"{parts.scheme}://{parts.netloc}"


def require_scope_admits(instance: InstanceSettings, base_url: str) -> NetworkPolicy:
    scope = instance.network_scope
    if scope is None:
        raise ConfigurationProblem("/network_scope", "a network scope admitting the provider's API is required")
    policy = NetworkPolicy.from_scope(scope)
    try:
        policy.check_url(base_url)
    except OutboundError:
        raise ConfigurationProblem("/network_scope", "the network scope does not admit the provider's API") from None
    return policy


def require_external_disclosure(instance: InstanceSettings) -> None:
    disclosure = instance.disclosure_scope
    if disclosure is None or not (disclosure["allow_query"] and disclosure["allow_external"]):
        raise ConfigurationProblem("/disclosure_scope", "must allow queries to external destinations")
    if instance.secret is not None and not disclosure["allow_credentials"]:
        raise ConfigurationProblem("/disclosure_scope", "must allow credentials when a credential is configured")


def base_url(instance: InstanceSettings, default: str) -> str:
    endpoint = instance.settings.get("endpoint")
    if endpoint is None:
        return default
    if "private_ca_ref" in endpoint:
        raise ConfigurationProblem("/endpoint/private_ca_ref", "private CA references are not yet supported")
    return str(endpoint["url"]).rstrip("/")


def interval_seconds(adapter: Mapping[str, Any], floor_ms: int) -> float:
    """The operator's ``min_interval_ms``, which may lengthen but never shorten the provider's published pace."""
    configured = int(adapter.get("min_interval_ms", floor_ms))
    if configured < floor_ms:
        raise ConfigurationProblem("/adapter_settings/min_interval_ms", f"must be at least {floor_ms}")
    return configured / 1000


def interval_schema(floor_ms: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": floor_ms, "maximum": 3_600_000}


def refuse_credential(instance: InstanceSettings) -> None:
    if "credential_ref" in instance.settings:
        raise ConfigurationProblem("/credential_ref", "this provider does not use a credential")


# The provider


class ApiSearchProvider:
    """A search provider over one hosted API. Subclasses build and interpret its requests."""

    implementation_id: ClassVar[str]
    constraints: ClassVar[tuple[str, ...]] = ()
    limitations: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self,
        *,
        base: str,
        categories: tuple[Category, ...],
        fetcher: Fetcher,
        pacer: Pacer,
        secret: Callable[[], str] | None = None,
    ) -> None:
        self.base = base
        self.categories = categories
        self._fetcher = fetcher
        self._pacer = pacer
        self._secret = secret
        self.token: str | None = None
        self._started = False

    # Lifecycle

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=self.implementation_id,
            family="search",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(
                CapabilityDeclaration(
                    capability="search.query",
                    categories=self.categories,
                    constraints=self.constraints,
                    limitations=self.limitations,
                ),
            ),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=self.implementation_id,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        if self._secret is not None:
            try:
                self.token = self._secret()
            except SecretUnavailable as error:
                issue = Issue(code="provider_unavailable", message=f"the provider's credential: {error}")
                health = Health(state="unavailable", unavailable_capabilities=("search.query",), issues=(issue,))
                return ProviderResult(outcome="failed", value=health, issues=(issue,))
        await self._fetcher.start()
        self._started = True
        return ProviderResult(outcome="completed", value=await self.health(context))

    async def health(self, context: LifecycleContext) -> Health:
        if self._started:
            return Health(state="ready")
        issue = Issue(code="provider_unavailable", message="the provider is not initialized", retryable=True)
        return Health(state="unavailable", unavailable_capabilities=("search.query",), issues=(issue,))

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        self._started = False
        await self._fetcher.stop()
        self.token = None
        return ProviderResult(outcome="completed", value=None)

    # Searching

    def credential(self) -> Credential | None:
        """The credential sent with each request; by default none."""
        return None

    async def query(
        self, request: SearchRequest, scope: CallScope
    ) -> tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]]:
        """Items, applied constraints, continuation and any partial-result issues; raises ``ApiFailure``."""
        raise NotImplementedError

    def refusal(self, reply: Reply) -> ApiFailure | None:
        """An adapter-specific reading of an unsuccessful answer, before the common one."""
        return None

    async def call(
        self,
        method: str,
        path: str,
        scope: CallScope,
        *,
        headers: Sequence[tuple[str, str]] = (),
        body: bytes | None = None,
    ) -> Reply:
        """Send one paced request and return a successful reply; raises ``ApiFailure`` otherwise."""
        async with self._pacer.slot(scope.deadline):
            remaining = scope.deadline - time.monotonic()
            if remaining <= 0:
                raise ApiFailure("timeout", "the request deadline has passed", retryable=True, outcome="timed_out")
            reply = await self._fetcher.fetch(
                method,
                self.base + path,
                headers=(("User-Agent", USER_AGENT), *headers),
                body=body,
                credential=self.credential(),
                timeout=remaining,
                budget_handle=scope.budget_handle,
            )
        if reply.status == 200:
            return reply
        failure = self.refusal(reply) or self._common_refusal(reply)
        if failure.issue.code == "rate_limited":
            wait = failure.issue.retry_after_ms
            self._pacer.block(RATE_LIMIT_PAUSE_SECONDS if wait is None else wait / 1000)
        raise failure

    def _common_refusal(self, reply: Reply) -> ApiFailure:
        status = reply.status
        if status == 429:
            wait = retry_seconds(reply)
            return ApiFailure(
                "rate_limited",
                "the provider is rate limiting",
                retryable=True,
                retry_after_ms=None if wait is None else int(wait * 1000),
            )
        if status == 401:
            if self.token is None:
                return ApiFailure("unauthorized", "the provider requires a credential")
            return ApiFailure("unauthorized", "the provider rejected the configured credential")
        if status == 403:
            return ApiFailure("access_restricted", "the provider refused the request")
        if status in (400, 422):
            return ApiFailure("invalid_request", "the provider could not process the query")
        return ApiFailure(
            "provider_unavailable", f"the provider answered with status {status}", retryable=status >= 500
        )

    async def search(self, request: SearchRequest, context: ProviderExecutionContext) -> ProviderResult[SearchResult]:
        if request.category not in self.categories:
            return _failed(ApiFailure("unsupported_capability", f"the category {request.category!r} is not served"))
        if request.freshness == "cache_only":
            return _failed(ApiFailure("unsupported_capability", "the provider has no cache"))
        if context.deadline_monotonic <= time.monotonic():
            return _failed(
                ApiFailure("timeout", "the request deadline has passed", retryable=True, outcome="timed_out")
            )
        if context.cancellation.requested():
            return _failed(ApiFailure("cancelled", "the request was canceled", outcome="cancelled"))
        found: tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]] | None = None
        failure: ApiFailure | None = None
        canceled = False
        async with anyio.create_task_group() as tasks:

            async def watch() -> None:
                nonlocal canceled
                await context.cancellation.wait()
                canceled = True
                tasks.cancel_scope.cancel()

            async def run() -> None:
                nonlocal found, failure
                with anyio.move_on_after(max(0.0, context.deadline_monotonic - time.monotonic())):
                    try:
                        found = await self.query(request, CallScope(context.deadline_monotonic, context.budget_handle))
                    except ApiFailure as error:
                        failure = error
                tasks.cancel_scope.cancel()

            tasks.start_soon(watch)
            tasks.start_soon(run)
        if failure is not None:
            return _failed(failure)
        if canceled:
            return _failed(ApiFailure("cancelled", "the request was canceled", outcome="cancelled"))
        if found is None:
            return _failed(
                ApiFailure("timeout", "the provider did not respond in time", retryable=True, outcome="timed_out")
            )
        items, dispositions, continuation, issues = found
        result = SearchResult(
            items=tuple(items),
            constraints=tuple(dispositions),
            observed_at=datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            upstream_cache_status="unknown",
            continuation=continuation,
        )
        return ProviderResult(outcome="partial" if issues else "completed", value=result, issues=issues)


def _failed(failure: ApiFailure) -> ProviderResult[SearchResult]:
    return ProviderResult(outcome=failure.outcome, value=None, issues=(failure.issue,))


def json_object(reply: Reply) -> dict[str, Any]:
    try:
        data = json.loads(reply.body)
    except UnicodeDecodeError, json.JSONDecodeError:
        raise ApiFailure("provider_unavailable", "the provider returned a response that is not JSON") from None
    if not isinstance(data, dict):
        raise ApiFailure("provider_unavailable", "the provider returned an unexpected response")
    return data
