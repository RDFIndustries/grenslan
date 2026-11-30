"""Scripted transport and settings for the specialized discovery adapters.

``ScriptedFetcher`` answers each request with the next queued reply and
records what was sent, so adapter tests check the exact request and the
interpretation of a provider answer without any network.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import anyio

from grenslan.discovery.api import ApiSearchProvider, Reply
from grenslan.network.backend import Resolver, system_resolver
from grenslan.network.client import Credential
from grenslan.providers.contract import (
    Category,
    LifecycleContext,
    Limits,
    ProviderExecutionContext,
    ProviderResult,
    SearchRequest,
    SearchResult,
)
from grenslan.providers.registry import InstanceSettings
from grenslan.service.execution import LEDGER, InvocationBudget

LIMITS = {"timeout_ms": 10_000, "max_download_bytes": 1_000_000, "max_concurrency": 4}
DISCLOSURE = {
    "allow_query": True,
    "allow_document_content": False,
    "allow_images": False,
    "allow_credentials": True,
    "allow_external": True,
}


def scope_for(*hosts: str) -> dict[str, Any]:
    return {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": host, "port": 443} for host in hosts],
    }


def instance(
    host: str,
    *,
    adapter: Mapping[str, Any] | None = None,
    secret: Callable[[], str] | None = None,
    scope: Mapping[str, Any] | None = None,
    disclosure: Mapping[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
    resolver: Resolver = system_resolver,
) -> InstanceSettings:
    settings: dict[str, Any] = {"family": "search", "enabled": True, "limits": {}}
    if adapter is not None:
        settings["adapter_settings"] = dict(adapter)
    if secret is not None:
        settings["credential_ref"] = "token"
    settings.update(extra or {})
    return InstanceSettings(
        provider_id="specialized",
        settings=settings,
        network_scope=scope_for(host) if scope is None else scope,
        disclosure_scope=DISCLOSURE if disclosure is None else disclosure,
        limits=LIMITS,
        secret=secret,
        resolver=resolver,
    )


@dataclass(frozen=True)
class Sent:
    method: str
    url: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    credential: Credential | None
    budget_handle: str | None = None

    @property
    def path(self) -> str:
        return urlsplit(self.url).path

    @property
    def query(self) -> dict[str, str]:
        return dict(parse_qsl(urlsplit(self.url).query, keep_blank_values=True))

    @property
    def form(self) -> dict[str, str]:
        return dict(parse_qsl((self.body or b"").decode(), keep_blank_values=True))

    def header(self, name: str) -> str | None:
        return next((value for key, value in self.headers if key.lower() == name.lower()), None)


@dataclass
class ScriptedFetcher:
    replies: list[Reply] = field(default_factory=list)
    sent: list[Sent] = field(default_factory=list)
    delay: float = 0.0
    started: bool = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Any,
        body: bytes | None,
        credential: Credential | None,
        timeout: float,
        budget_handle: str | None = None,
    ) -> Reply:
        self.sent.append(Sent(method, url, tuple(headers), body, credential, budget_handle))
        if self.delay:
            await anyio.sleep(self.delay)
        if not self.replies:
            raise AssertionError("no scripted reply left")
        return self.replies.pop(0)


def ok(payload: Any, *headers: tuple[str, str]) -> Reply:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return Reply(200, tuple(headers), body)


def status(code: int, payload: Any = b"", *headers: tuple[str, str]) -> Reply:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return Reply(code, tuple(headers), body)


class _Cancellation:
    def __init__(self) -> None:
        self.event = anyio.Event()

    def requested(self) -> bool:
        return self.event.is_set()

    async def wait(self) -> None:
        await self.event.wait()


def context(deadline: float = 10.0, cancellation: _Cancellation | None = None) -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_test",
        operation_id=None,
        provider_id="specialized",
        deadline_monotonic=time.monotonic() + deadline,
        limits=Limits(
            **{name: 1_000_000 for name in Limits.__slots__ if name not in ("max_redirects", "max_retries")},
            max_redirects=0,
            max_retries=0,
        ),
        budget_handle=LEDGER.open(InvocationBudget(deadline=0.0, download_bytes=1 << 40, output_bytes=1)),
        resource_scope=(),
        resources=None,  # type: ignore[arg-type]
        cancellation=cancellation or _Cancellation(),
        network_scope_id="scope",
        disclosure_scope_id="disclosure",
    )


def lifecycle() -> LifecycleContext:
    return LifecycleContext(
        provider_id="specialized", deadline_monotonic=time.monotonic() + 5, cancellation=_Cancellation()
    )


def request(
    query: str = "graphene thermal conductivity", category: Category = "academic", **fields: Any
) -> SearchRequest:
    return SearchRequest(query=query, category=category, max_results=fields.pop("max_results", 10), **fields)


async def started(provider: ApiSearchProvider) -> ApiSearchProvider:
    outcome = await provider.initialize(lifecycle())
    assert outcome.outcome == "completed", outcome.issues
    return provider


async def run(provider: ApiSearchProvider, **fields: Any) -> ProviderResult[SearchResult]:
    return await provider.search(request(**fields), context())


def no_pause(provider: ApiSearchProvider) -> ApiSearchProvider:
    """Remove the pacing interval so a test can make several requests quickly."""
    provider._pacer.interval = 0
    return provider


def scripted(provider: ApiSearchProvider, *replies: Reply, delay: float = 0.0) -> ScriptedFetcher:
    """Replace the provider's outbound fetcher with a scripted one."""
    fetcher = ScriptedFetcher(list(replies), delay=delay)
    provider._fetcher = fetcher
    return fetcher
