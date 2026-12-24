"""The ``searxng`` search provider: bundled (``deployment: internal``) or an approved external instance.

Configuration (provider configuration schema, ``search`` and ``adapter_settings``):

- ``search.upstream_engines``: required, non-empty. These are the only engines
  queried. In bundled mode no other engine is even loaded (S3). For an
  external instance each request names them, so the instance's other engines
  are not used.
- ``search.contact_url``: optional, bundled mode only. A value of the
  operator's choosing, passed unchanged to SearXNG's ``general.contact_url``,
  which SearXNG appends to its own User-Agent. Every configured engine that
  sends that User-Agent carries it (the list for the pinned build is in
  ``grenslan.searxng.settings``). Without it SearXNG does not load the
  engines in ``CONTACT_ENGINES``. SearXNG strips a leading ``mailto:`` and
  surrounding whitespace, so a value that is empty after that counts as absent
  when the reason an engine did not load is chosen. The value is still
  accepted and passed on unchanged.
- ``adapter_settings.categories``: the Grenslan categories these engines serve.
  Results are kept only if SearXNG reports the requested category for them.
- ``adapter_settings.engine_timeout_ms``: SearXNG's per-engine timeout. It must
  be below the instance's ``timeout_ms``.
- ``adapter_settings.default_safe_search`` (``off``, ``moderate``, ``strict``)
  and ``default_language`` (``auto`` or a tag such as ``en`` or ``en-GB``):
  optional. When set, they are sent with every search that does not specify
  its own value. A value in the request takes precedence. When unset, the
  instance's own defaults apply.
- Bundled mode also needs ``adapter_settings.install_prefix`` (from
  ``packaging/searxng/install.sh``) and ``startup_timeout_ms``. It needs a
  network scope listing the engines' https destinations, without
  ``public_web``.

In bundled mode, the engines the instance actually loaded are read at startup
and on every explicit health refresh (PC-013); the service does not schedule
health refreshes. A configured engine it did not load is reported by name and
reason: as an issue of the health report (``degraded``), as a limitation of the
``search.query`` declaration and as an issue of every search, which then
answers ``partial`` at best and is sent only to the loaded engines. With no
configured engine loaded the provider is ``unavailable``. An external
instance's engines are not checked.

The disclosure scope must allow queries to external destinations, because
every search sends the query to upstream engines. The query is sent by POST,
so it does not appear in URLs or access logs. No user, agent or application
context is sent.
"""

from __future__ import annotations

import datetime
import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlencode, urlsplit

import anyio
import httpcore2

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
    Metadata,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    SearchRequest,
    SearchResult,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings
from grenslan.searxng.bundled import BundledSearxng, BundledSettings, SearxngUnavailable
from grenslan.searxng.settings import ENGINE_NAME
from grenslan.service.execution import LEDGER, BudgetExhausted

IMPLEMENTATION_ID = "searxng"
MANIFEST = Path(__file__).with_name("manifest.json")
# The SearXNG build this provider is written for; packaging/searxng/SOURCE.
SEARXNG_COMMIT = "21ec6283bd8708c3a8c732a6e3d2bcc232957bba"

# Grenslan category to the SearXNG category its results carry.
CATEGORIES: Mapping[str, str] = {
    "general": "general",
    "news": "news",
    "images": "images",
    "video": "videos",
    "academic": "science",
    "software": "it",
    "maps": "map",
}
# Engines that SearXNG refuses to load unless general.contact_url is set (their setup functions in
# searx/engines/wikipedia.py, wikidata.py and openstreetmap.py in the pinned build). Other engines
# also send the value, in SearXNG's own User-Agent, but load without it.
CONTACT_ENGINES = frozenset({"wikipedia", "wikidata", "openstreetmap"})
CONTACT_REASON = "the engine requires an operator contact (search.contact_url)"
NOT_LOADED_REASON = "the search instance did not load this engine"
LANGUAGE = re.compile(r"^[a-z]{2,3}(-[A-Z]{2})?$")
SafeSearch = Literal["off", "moderate", "strict"]
SAFE_SEARCH: Mapping[SafeSearch, str] = {"off": "0", "moderate": "1", "strict": "2"}
RESOLUTION = re.compile("^\\s*(\\d{1,6})\\s*[x\u00d7]\\s*(\\d{1,6})\\s*$")
MAX_URL_LENGTH = 8192
MAX_PAGES = 10
# Continuation: the SearXNG page, how many of its results were already passed on, and the
# number of results on earlier pages (so ranks count from the start of the search).
CONTINUATION = re.compile(r"^p([1-9][0-9]?)o([0-9]{1,4})b([0-9]{1,6})$")
UNSUPPORTED_CONSTRAINTS = (
    "region",
    "date_from",
    "date_to",
    "include_domains",
    "exclude_domains",
    "file_types",
    "min_width",
    "min_height",
)
LIMITATIONS = (
    "Results come from the configured upstream engines; their availability, ranking and coverage vary.",
    "Category filtering keeps results SearXNG labels with the requested category; it is applied locally.",
    "Region, date, domain, file-type and image-size constraints are not supported.",
    f"Continuation follows SearXNG's result pages, up to page {MAX_PAGES}.",
)

SETTINGS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["categories", "engine_timeout_ms"],
    "properties": {
        "categories": {
            "type": "array",
            "minItems": 1,
            "uniqueItems": True,
            "items": {"enum": sorted(CATEGORIES)},
        },
        "engine_timeout_ms": {"type": "integer", "minimum": 100},
        "install_prefix": {"type": "string", "pattern": "^/", "maxLength": 4096},
        "startup_timeout_ms": {"type": "integer", "minimum": 1000},
        "default_safe_search": {"enum": sorted(SAFE_SEARCH)},
        "default_language": {"type": "string", "pattern": "^(auto|[a-z]{2,3}(-[A-Z]{2})?)$"},
    },
}


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes

    def header(self, name: str) -> str | None:
        return next((value for key, value in self.headers if key.lower() == name.lower()), None)


_BUDGET_EXHAUSTED = "the request's download budget is exhausted"


class TransportFailure(Exception):
    def __init__(self, code: IssueCode, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.issue = Issue(code=code, message=message, retryable=retryable)


class Transport(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def healthy(self) -> bool: ...
    async def loaded_engines(self) -> frozenset[str] | None:
        """The engines the instance loaded, or None when they are not checked; raises TransportFailure."""
        ...

    async def search(self, form: bytes, *, max_bytes: int, budget_handle: str | None = None) -> Reply: ...


FORM_HEADERS = (("Content-Type", "application/x-www-form-urlencoded"), ("Accept", "application/json"))


class BundledTransport:
    """The bundled, confined SearXNG process, reached over its Unix socket."""

    def __init__(self, bundled: BundledSearxng) -> None:
        self._bundled = bundled
        self._pool: httpcore2.AsyncConnectionPool | None = None

    async def start(self) -> None:
        await self.stop()  # a start after an earlier one replaces its process and connections
        await self._bundled.start()
        self._pool = httpcore2.AsyncConnectionPool(uds=str(self._bundled.socket_path), retries=0)

    @property
    def startup_allowance(self) -> float:
        return self._bundled.startup_allowance

    async def stop(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None
        await self._bundled.stop()

    async def healthy(self) -> bool:
        return self._pool is not None and await self._bundled.healthy()

    async def loaded_engines(self) -> frozenset[str]:
        try:
            return await self._bundled.loaded_engines()
        except SearxngUnavailable as error:
            raise TransportFailure("provider_unavailable", str(error), retryable=True) from None

    async def search(self, form: bytes, *, max_bytes: int, budget_handle: str | None = None) -> Reply:
        if self._pool is None:
            raise TransportFailure("provider_unavailable", "bundled SearXNG is not running", retryable=True)
        headers = [(name.encode(), value.encode()) for name, value in FORM_HEADERS]
        try:
            async with self._pool.stream("POST", "http://searxng/search", headers=headers, content=form) as response:
                body = bytearray()
                async for chunk in response.aiter_stream():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise TransportFailure("resource_limit", "the SearXNG response is too large", retryable=False)
                    if budget_handle is not None:
                        try:
                            LEDGER.charge(budget_handle, len(chunk))
                        except BudgetExhausted:
                            raise TransportFailure("resource_limit", _BUDGET_EXHAUSTED, retryable=False) from None
                return Reply(
                    response.status,
                    tuple((key.decode("latin-1"), value.decode("latin-1")) for key, value in response.headers),
                    bytes(body),
                )
        except (httpcore2.NetworkError, httpcore2.ProtocolError, httpcore2.TimeoutException) as error:
            raise TransportFailure("provider_unavailable", "bundled SearXNG did not answer", retryable=True) from error


class ExternalTransport:
    """An approved external SearXNG instance, reached through outbound enforcement.

    ``credential`` and ``private_ca`` read the instance's bearer token and CA
    bundle when the transport starts. The token is attached only to requests
    for the instance's own origin and redirects are not followed, so it is
    never sent anywhere else. With a CA bundle, that bundle alone verifies the
    instance; verification is never turned off.
    """

    def __init__(
        self,
        endpoint: str,
        policy: NetworkPolicy,
        *,
        timeout: float,
        resolver: Resolver,
        credential: Callable[[], str] | None = None,
        private_ca: Callable[[], str] | None = None,
    ) -> None:
        self._base = endpoint.rstrip("/")
        self._policy = policy
        self._timeout = timeout
        self._read_credential = credential
        self._read_ca = private_ca
        self._resolver = resolver
        self._credential: Credential | None = None
        self._client: OutboundClient | None = None

    async def start(self) -> None:
        try:
            token = self._read_credential() if self._read_credential is not None else None
            ca = self._read_ca() if self._read_ca is not None else None
        except SecretUnavailable as error:
            raise SearxngUnavailable(f"the provider's credential: {error}") from None
        await self.stop()  # a start after an earlier one replaces its client
        if token is not None:
            self._credential = Credential(_origin(self._base), (("Authorization", f"Bearer {token}"),))
        self._client = OutboundClient(
            self._policy, resolver=self._resolver, ssl_context=outbound_ssl_context(ca_data=ca), max_redirects=0
        )

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._credential = None

    def _require(self) -> OutboundClient:
        if self._client is None:
            raise TransportFailure("provider_unavailable", "the provider is not initialized", retryable=True)
        return self._client

    async def healthy(self) -> bool:
        try:
            response = await self._require().request(
                "GET", f"{self._base}/healthz", timeout=self._timeout, credential=self._credential
            )
        except OutboundError, TransportFailure:
            return False
        return response.status == 200

    async def loaded_engines(self) -> None:
        """Not checked: an external instance's engines belong to its operator."""
        return None

    async def search(self, form: bytes, *, max_bytes: int, budget_handle: str | None = None) -> Reply:
        client = self._require()
        try:
            client_reply = await client.request(
                "POST",
                f"{self._base}/search",
                headers=FORM_HEADERS,
                body=form,
                timeout=self._timeout,
                credential=self._credential,
                budget_handle=budget_handle,
            )
        except OutboundError as error:
            raise _outbound_failure(error) from error
        if len(client_reply.body) > max_bytes:
            raise TransportFailure("resource_limit", "the SearXNG response is too large", retryable=False)
        return Reply(client_reply.status, client_reply.headers, client_reply.body)


def _outbound_failure(error: OutboundError) -> TransportFailure:
    if error.kind == "denied":
        return TransportFailure(
            "access_restricted", "the SearXNG endpoint is not an approved destination", retryable=False
        )
    if error.kind == "timeout":
        return TransportFailure("timeout", "the SearXNG instance did not respond in time", retryable=True)
    if error.kind == "too_large":
        return TransportFailure("resource_limit", "the SearXNG response is too large", retryable=False)
    if error.kind == "budget":
        return TransportFailure("resource_limit", _BUDGET_EXHAUSTED, retryable=False)
    if error.kind == "tls":
        return TransportFailure("network_error", "TLS verification of the SearXNG instance failed", retryable=False)
    return TransportFailure(
        "network_error", f"the SearXNG instance could not be reached ({error.kind})", retryable=True
    )


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _http_url(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_URL_LENGTH:
        return None
    parts = urlsplit(value)
    return value if parts.scheme in ("http", "https") and parts.netloc else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else "unknown reason"
    return "".join(character for character in text if character.isprintable())[:120]


def _discovery(rank: int, result: Mapping[str, Any], category: Category) -> Discovery | None:
    url = _http_url(result.get("url"))
    if url is None:
        return None
    engines = [name for name in result.get("engines", ()) if isinstance(name, str)]
    metadata: list[tuple[str, str | int | float | bool | None]] = []
    if len(engines) > 1:
        metadata.append(("upstream_engines", ",".join(sorted(engines))))
    published = _text(result.get("publishedDate"))
    fields: dict[str, Any] = {
        "original_rank": rank,
        "url": url,
        "title": _text(result.get("title")),
        "snippet": _text(result.get("content")),
        "upstream_engine": _text(result.get("engine")),
        "category_metadata": tuple(metadata),
    }
    if published is not None:
        fields["metadata"] = Metadata(published_at=published)
    if category == "images":
        fields["image_url"] = _http_url(result.get("img_src"))
        fields["thumbnail_url"] = _http_url(result.get("thumbnail_src"))
        fields["source_page_url"] = url
        size = RESOLUTION.match(result["resolution"]) if isinstance(result.get("resolution"), str) else None
        if size is not None:
            fields["width"], fields["height"] = int(size.group(1)), int(size.group(2))
    return Discovery(**fields)


class SearxngProvider:
    def __init__(
        self,
        engines: tuple[str, ...],
        categories: tuple[Category, ...],
        transport: Transport,
        max_bytes: int,
        *,
        default_safe_search: SafeSearch | None = None,
        default_language: str | None = None,
        contact_configured: bool = False,
        startup_timeout_seconds: float | None = None,
    ) -> None:
        self._contact_configured = contact_configured
        self._startup_timeout_seconds = startup_timeout_seconds
        # Configured engines the instance did not load, with the reason, as of the last health check.
        self._unloaded: dict[str, str] = {}
        self._default_safe_search = default_safe_search
        self._default_language = default_language
        self._engines = engines
        self._categories = categories
        self._transport = transport
        self._max_bytes = max_bytes

    @property
    def startup_timeout_seconds(self) -> float | None:
        """A bundled instance's start-up allowance: SearXNG's start-up time and the checks after it (PC-010)."""
        return self._startup_timeout_seconds

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="search",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(
                CapabilityDeclaration(
                    capability="search.query",
                    categories=self._categories,
                    constraints=("language", "safe_search"),
                    limitations=LIMITATIONS
                    + tuple(
                        f"Upstream engine {name!r} is unavailable: {reason}." for name, reason in self._unloaded.items()
                    ),
                ),
            ),
            supported_platforms=("linux-x86_64", "linux-aarch64"),
            dependency_manifest_id="searxng",
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        try:
            await self._transport.start()
        except SearxngUnavailable as error:
            issue = Issue(code="provider_unavailable", message=str(error))
            return ProviderResult(outcome="failed", value=Health(state="unavailable", issues=(issue,)), issues=(issue,))
        return ProviderResult(outcome="completed", value=await self.health(context))

    async def health(self, context: LifecycleContext) -> Health:
        if not await self._transport.healthy():
            issue = Issue(code="provider_unavailable", message="SearXNG is not answering", retryable=True)
            return Health(state="unavailable", unavailable_capabilities=("search.query",), issues=(issue,))
        try:
            loaded = await self._transport.loaded_engines()
        except TransportFailure as failure:
            return Health(state="unavailable", unavailable_capabilities=("search.query",), issues=(failure.issue,))
        self._unloaded = (
            {} if loaded is None else {name: self._reason(name) for name in self._engines if name not in loaded}
        )
        issues = self._unloaded_issues(self._unloaded)
        if not issues:
            return Health(state="ready")
        if len(self._unloaded) == len(self._engines):
            return Health(state="unavailable", unavailable_capabilities=("search.query",), issues=issues)
        return Health(state="degraded", issues=issues)

    def _reason(self, engine: str) -> str:
        return CONTACT_REASON if engine in CONTACT_ENGINES and not self._contact_configured else NOT_LOADED_REASON

    @staticmethod
    def _unloaded_issues(unloaded: Mapping[str, str]) -> tuple[Issue, ...]:
        return tuple(
            Issue(code="provider_unavailable", message=f"upstream engine {name!r} is unavailable: {reason}")
            for name, reason in unloaded.items()
        )

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        await self._transport.stop()
        return ProviderResult(outcome="completed", value=None)

    def _form(
        self, request: SearchRequest, page: int, engines: Sequence[str]
    ) -> tuple[bytes, list[ConstraintDisposition]]:
        fields = [("q", request.query), ("format", "json"), ("engines", ",".join(engines)), ("pageno", str(page))]
        dispositions = [ConstraintDisposition("category", "locally_applied", "results labeled with the category")]
        if request.language is not None:
            if LANGUAGE.fullmatch(request.language):
                fields.append(("language", request.language))
                dispositions.append(ConstraintDisposition("language", "provider_applied"))
            else:
                dispositions.append(ConstraintDisposition("language", "unsupported", "not a supported language tag"))
        elif self._default_language is not None:
            fields.append(("language", self._default_language))
            dispositions.append(ConstraintDisposition("language", "provider_applied", "operator default"))
        if request.safe_search is not None:
            fields.append(("safesearch", SAFE_SEARCH[request.safe_search]))
            dispositions.append(ConstraintDisposition("safe_search", "provider_applied"))
        elif self._default_safe_search is not None:
            fields.append(("safesearch", SAFE_SEARCH[self._default_safe_search]))
            dispositions.append(ConstraintDisposition("safe_search", "provider_applied", "operator default"))
        for name in UNSUPPORTED_CONSTRAINTS:
            if getattr(request, name) not in (None, ()):
                dispositions.append(ConstraintDisposition(name, "unsupported"))
        return urlencode(fields).encode("ascii"), dispositions

    @staticmethod
    def _failed(
        code: IssueCode, message: str, *, outcome: Outcome = "failed", retryable: bool = False
    ) -> ProviderResult[SearchResult]:
        return ProviderResult(
            outcome=outcome, value=None, issues=(Issue(code=code, message=message, retryable=retryable),)
        )

    async def search(self, request: SearchRequest, context: ProviderExecutionContext) -> ProviderResult[SearchResult]:
        if request.category not in self._categories:
            return self._failed("unsupported_capability", f"the category {request.category!r} is not configured")
        position = (1, 0, 0)
        if request.continuation is not None:
            match = CONTINUATION.fullmatch(request.continuation)
            if match is None or int(match.group(1)) > MAX_PAGES:
                return self._failed("invalid_request", "the continuation is not valid for this provider")
            position = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if request.freshness == "cache_only":
            return self._failed("unsupported_capability", "the provider has no cache")
        unloaded = dict(self._unloaded)
        missing = self._unloaded_issues(unloaded)
        engines = [name for name in self._engines if name not in unloaded]
        if not engines:
            return ProviderResult(outcome="failed", value=None, issues=missing)
        result = await self._send(request, context, position, engines, unloaded)
        if missing and result.issues[: len(missing)] != missing:
            # Every search that would have used a missing engine names it, whatever else happened.
            result = ProviderResult(outcome=result.outcome, value=result.value, issues=missing + result.issues)
        return result

    async def _send(
        self,
        request: SearchRequest,
        context: ProviderExecutionContext,
        position: tuple[int, int, int],
        engines: Sequence[str],
        unloaded: Mapping[str, str],
    ) -> ProviderResult[SearchResult]:
        remaining = context.deadline_monotonic - time.monotonic()
        if remaining <= 0:
            return self._failed("timeout", "the request deadline has passed", outcome="timed_out", retryable=True)
        if context.cancellation.requested():
            return self._failed("cancelled", "the request was canceled", outcome="cancelled")
        form, dispositions = self._form(request, position[0], engines)
        reply: Reply | None = None
        failure: TransportFailure | None = None
        canceled = False
        async with anyio.create_task_group() as tasks:

            async def watch() -> None:
                nonlocal canceled
                await context.cancellation.wait()
                canceled = True
                tasks.cancel_scope.cancel()

            async def send() -> None:
                nonlocal reply, failure
                with anyio.move_on_after(remaining):
                    try:
                        reply = await self._transport.search(
                            form, max_bytes=self._max_bytes, budget_handle=context.budget_handle
                        )
                    except TransportFailure as error:
                        failure = error
                tasks.cancel_scope.cancel()

            tasks.start_soon(watch)
            tasks.start_soon(send)
        if failure is not None:
            outcome: Outcome = "timed_out" if failure.issue.code == "timeout" else "failed"
            return ProviderResult(outcome=outcome, value=None, issues=(failure.issue,))
        if canceled:
            return self._failed("cancelled", "the request was canceled", outcome="cancelled")
        if reply is None:
            return self._failed("timeout", "SearXNG did not respond in time", outcome="timed_out", retryable=True)
        return self._interpret(reply, request, dispositions, position, unloaded)

    def _interpret(
        self,
        reply: Reply,
        request: SearchRequest,
        dispositions: Sequence[ConstraintDisposition],
        position: tuple[int, int, int] = (1, 0, 0),
        unloaded: Mapping[str, str] | None = None,
    ) -> ProviderResult[SearchResult]:
        unloaded = unloaded or {}
        if reply.status == 429:
            retry_after = reply.header("Retry-After")
            delay = int(retry_after) * 1000 if retry_after is not None and retry_after.isdigit() else None
            issue = Issue(code="rate_limited", message="SearXNG is rate limiting", retryable=True, retry_after_ms=delay)
            return ProviderResult(outcome="failed", value=None, issues=(issue,))
        if reply.status == 403:
            return self._failed("access_restricted", "SearXNG refused the search; JSON output may be disabled")
        if reply.status != 200:
            return self._failed("provider_unavailable", f"SearXNG answered with status {reply.status}", retryable=True)
        try:
            data = json.loads(reply.body)
        except UnicodeDecodeError, json.JSONDecodeError:
            return self._failed("provider_unavailable", "SearXNG returned a response that is not JSON")
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            return self._failed("provider_unavailable", "SearXNG returned an unexpected response")
        wanted = CATEGORIES[request.category]
        page, offset, base = position
        raw = data["results"]
        items: list[Discovery] = []
        continuation: str | None = None
        for index, result in enumerate(raw[offset:], start=offset + 1):
            if len(items) >= request.max_results:
                continuation = f"p{page}o{index - 1}b{base}"
                break
            if not isinstance(result, dict) or result.get("category") != wanted:
                continue
            discovery = _discovery(base + index, result, request.category)
            if discovery is not None:
                items.append(discovery)
        else:
            if raw and page < MAX_PAGES:
                continuation = f"p{page + 1}o0b{base + len(raw)}"
        unresponsive = [
            (entry[0], entry[1])
            for entry in data.get("unresponsive_engines", ())
            if isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str)
        ]
        issues = self._unloaded_issues(unloaded) + tuple(
            Issue(
                code="network_error",
                message=f"upstream engine {_short(name)!r} did not respond: {_short(reason)}",
                retryable=True,
            )
            for name, reason in unresponsive
        )
        outcome: Outcome = "completed"
        if unresponsive or unloaded:
            searched = {name for name in self._engines if name not in unloaded}
            all_failed = bool(unresponsive) and {name for name, _ in unresponsive} >= searched
            outcome = "failed" if all_failed and not items else "partial"
        result = SearchResult(
            items=tuple(items),
            constraints=tuple(dispositions),
            observed_at=_now(),
            upstream_cache_status="unknown",
            continuation=continuation,
        )
        return ProviderResult(outcome=outcome, value=result if outcome != "failed" else None, issues=issues)


def _problem(location: str, reason: str) -> ConfigurationProblem:
    return ConfigurationProblem(location, reason)


def create(instance: InstanceSettings) -> SearxngProvider:
    settings = instance.settings
    adapter = settings.get("adapter_settings")
    if adapter is None:
        raise _problem("/adapter_settings", "required for the searxng implementation")
    engines = tuple(settings["search"].get("upstream_engines", ()))
    if not engines:
        raise _problem("/search/upstream_engines", "at least one upstream engine is required")
    for engine in engines:
        if not ENGINE_NAME.fullmatch(engine):
            raise _problem(
                "/search/upstream_engines", "engine names are lower-case letters, digits, spaces, '.', '_' or '-'"
            )
    timeout_ms = int(instance.limits["timeout_ms"])
    engine_timeout_ms = int(adapter["engine_timeout_ms"])
    if engine_timeout_ms >= timeout_ms:
        raise _problem("/adapter_settings/engine_timeout_ms", "must be less than the effective timeout_ms")
    disclosure = instance.disclosure_scope
    if disclosure is None or not (disclosure["allow_query"] and disclosure["allow_external"]):
        raise _problem("/disclosure_scope", "must allow queries to external destinations")
    if instance.secret is not None and not disclosure["allow_credentials"]:
        raise _problem("/disclosure_scope", "must allow credentials when a credential is configured")
    max_bytes = int(instance.limits["max_download_bytes"])
    categories: tuple[Category, ...] = tuple(adapter["categories"])
    deployment = settings["search"]["deployment"]
    contact_url = settings["search"].get("contact_url")
    transport: Transport
    if deployment == "internal":
        transport = _bundled_transport(instance, adapter, engines, engine_timeout_ms, timeout_ms, contact_url)
        startup_timeout_seconds: float | None = transport.startup_allowance
    else:
        if contact_url is not None:
            raise _problem("/search/contact_url", "applies only to a bundled (internal) deployment")
        transport = _external_transport(instance, adapter, timeout_ms)
        startup_timeout_seconds = None
    return SearxngProvider(
        engines,
        categories,
        transport,
        max_bytes,
        default_safe_search=adapter.get("default_safe_search"),
        default_language=adapter.get("default_language"),
        contact_configured=contact_url is not None and bool(contact_url.removeprefix("mailto:").strip()),
        startup_timeout_seconds=startup_timeout_seconds,
    )


def _bundled_transport(
    instance: InstanceSettings,
    adapter: Mapping[str, Any],
    engines: tuple[str, ...],
    engine_timeout_ms: int,
    timeout_ms: int,
    contact_url: str | None,
) -> BundledTransport:
    for name in ("install_prefix", "startup_timeout_ms"):
        if name not in adapter:
            raise _problem(f"/adapter_settings/{name}", "required for a bundled (internal) deployment")
    scope = instance.network_scope
    if scope is None:
        raise _problem("/network_scope", "a bundled deployment needs a network scope listing its engines' destinations")
    if scope["public_web"]:
        raise _problem(
            "/network_scope", "a bundled deployment's scope must list destinations, not admit the public web"
        )
    if any(destination["scheme"] != "https" for destination in scope["destinations"]):
        raise _problem("/network_scope", "bundled SearXNG reaches https destinations only")
    concurrency = int(instance.limits["max_concurrency"])
    settings = BundledSettings(
        install_prefix=Path(adapter["install_prefix"]),
        engines=engines,
        request_timeout=engine_timeout_ms / 1000,
        max_request_timeout=timeout_ms / 1000,
        threads=concurrency,
        startup_timeout=int(adapter["startup_timeout_ms"]) / 1000,
        tunnel_connect_timeout=engine_timeout_ms / 1000,
        tunnel_idle_timeout=timeout_ms / 1000,
        max_tunnels=concurrency * len(engines),
        expected_commit=SEARXNG_COMMIT,
        contact_url=contact_url,
    )
    return BundledTransport(BundledSearxng(settings, NetworkPolicy.from_scope(scope), resolver=instance.resolver))


def _external_transport(instance: InstanceSettings, adapter: Mapping[str, Any], timeout_ms: int) -> ExternalTransport:
    for name in ("install_prefix", "startup_timeout_ms"):
        if name in adapter:
            raise _problem(f"/adapter_settings/{name}", "applies only to a bundled (internal) deployment")
    endpoint = instance.settings["endpoint"]
    https = urlsplit(endpoint["url"]).scheme == "https"
    if "private_ca_ref" in endpoint and not https:
        raise _problem("/endpoint/private_ca_ref", "a private CA applies only to an https endpoint")
    if "credential_ref" in instance.settings and not https:
        raise _problem("/credential_ref", "a credential is sent only to an https endpoint")
    assert instance.network_scope is not None  # noqa: S101 - required with an endpoint by the configuration schema
    return ExternalTransport(
        endpoint["url"],
        NetworkPolicy.from_scope(instance.network_scope),
        timeout=timeout_ms / 1000,
        resolver=instance.resolver,
        credential=instance.secret,
        private_ca=instance.private_ca,
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
