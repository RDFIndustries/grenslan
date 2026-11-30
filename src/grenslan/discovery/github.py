"""The ``github`` search provider: repositories, and code with a token, from the GitHub REST search API.

- Endpoint: ``https://api.github.com`` (``endpoint.url`` may name another
  base, such as a GitHub Enterprise Server API the operator approves). API
  version ``2026-03-10`` is requested explicitly. GitHub takes searches by
  GET, so the query appears in the request URL sent to GitHub.
- Category ``software`` searches repositories (``/search/repositories``).
  Category ``technical`` searches code (``/search/code``) and is served only
  when a token is configured, because GitHub requires one for code search.
- Query: GitHub search syntax, passed as given, in GitHub's best-match order.
  No sort by stars, forks or other popularity is requested.
- ``credential_ref``: optional GitHub token, sent as a bearer token. Without
  one, GitHub allows 10 searches a minute per address.
- Pacing: at least 6 seconds apart without a token and 2 seconds with one, one
  at a time, per GitHub's search limits. A rate-limit answer is honoured until
  GitHub's reset time.

Records carry the repository or file URL, its name, the repository
description and its licence. Code itself is not retrieved; each repository's
code is licensed by its owners.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from grenslan.discovery.api import (
    ApiFailure,
    ApiSearchProvider,
    CallScope,
    OutboundFetcher,
    Pacer,
    Reply,
    base_url,
    http_url,
    interval_schema,
    interval_seconds,
    json_object,
    origin_of,
    page_of,
    require_external_disclosure,
    require_scope_admits,
    retry_seconds,
    take_page,
    text,
)
from grenslan.network.client import Credential
from grenslan.providers.contract import ConstraintDisposition, Discovery, Issue, SearchRequest
from grenslan.providers.registry import Implementation, InstanceSettings

IMPLEMENTATION_ID = "github"
MANIFEST = Path(__file__).with_name("github.manifest.json")
DEFAULT_BASE = "https://api.github.com"
API_VERSION = "2026-03-10"
ANONYMOUS_INTERVAL_MS = 6000
TOKEN_INTERVAL_MS = 2000
MAX_QUERY_CHARS = 256
HEADERS = (("Accept", "application/vnd.github+json"), ("X-GitHub-Api-Version", API_VERSION))

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"min_interval_ms": interval_schema(TOKEN_INTERVAL_MS)},
}


def _repository(rank: int, item: Any) -> Discovery | None:
    if not isinstance(item, dict):
        return None
    url = http_url(item.get("html_url"))
    name = text(item.get("full_name"))
    if url is None:
        return None
    category_metadata: list[tuple[str, str]] = []
    if name is not None:
        category_metadata.append(("repository", name))
    licence = item.get("license")
    spdx = text(licence.get("spdx_id")) if isinstance(licence, dict) else None
    if spdx is not None and spdx != "NOASSERTION":
        category_metadata.append(("license", spdx))
    return Discovery(
        original_rank=rank,
        url=url,
        title=name,
        snippet=text(item.get("description")),
        category_metadata=tuple(category_metadata),
    )


def _code(rank: int, item: Any) -> Discovery | None:
    if not isinstance(item, dict):
        return None
    url = http_url(item.get("html_url"))
    repository = item.get("repository")
    name = text(repository.get("full_name")) if isinstance(repository, dict) else None
    path = text(item.get("path"))
    if url is None:
        return None
    title = f"{name}: {path}" if name and path else path or name
    return Discovery(
        original_rank=rank,
        url=url,
        title=title,
        category_metadata=(("repository", name),) if name else (),
    )


class GithubProvider(ApiSearchProvider):
    implementation_id = IMPLEMENTATION_ID
    limitations = (
        "The query is sent to GitHub in the request URL and uses GitHub search syntax.",
        "GitHub returns at most 1,000 results per search and omits resources the token cannot access.",
        "Code search (category technical) requires a configured token.",
        "Without a token GitHub allows 10 searches a minute; requests are paced accordingly.",
    )

    def credential(self) -> Credential | None:
        if self.token is None:
            return None
        return Credential(origin_of(self.base), (("Authorization", f"Bearer {self.token}"),))

    def refusal(self, reply: Reply) -> ApiFailure | None:
        if reply.status not in (403, 429):
            return None
        wait = retry_seconds(reply)
        reset = reply.header("x-ratelimit-reset")
        if wait is None and reply.header("x-ratelimit-remaining") == "0" and reset is not None and reset.isdigit():
            wait = max(0.0, int(reset) - time.time())
        if wait is None and reply.status == 403:
            return None
        return ApiFailure(
            "rate_limited",
            "GitHub is rate limiting",
            retryable=True,
            retry_after_ms=None if wait is None else int(wait * 1000),
        )

    async def query(
        self, request: SearchRequest, scope: CallScope
    ) -> tuple[list[Discovery], list[ConstraintDisposition], str | None, tuple[Issue, ...]]:
        if len(request.query) > MAX_QUERY_CHARS:
            raise ApiFailure("invalid_request", f"GitHub accepts queries of at most {MAX_QUERY_CHARS} characters")
        position = page_of(request.continuation, request.max_results)
        endpoint, interpret = (
            ("/search/code", _code) if request.category == "technical" else ("/search/repositories", _repository)
        )
        parameters = urlencode({"q": request.query, "per_page": position.size, "page": position.page})
        data = json_object(await self.call("GET", f"{endpoint}?{parameters}", scope, headers=HEADERS))
        found = data.get("items")
        if not isinstance(found, list):
            raise ApiFailure("provider_unavailable", "GitHub returned an unexpected response")
        total = data.get("total_count")
        chosen, continuation = take_page(
            position, found, request.max_results, total if isinstance(total, int) else None
        )
        items = [discovery for rank, item in chosen if (discovery := interpret(rank, item))]
        issues: tuple[Issue, ...] = ()
        if data.get("incomplete_results") is True:
            issues = (
                Issue(
                    code="timeout",
                    message="GitHub reported that the search timed out; results may be incomplete",
                    retryable=True,
                ),
            )
        return items, [], continuation, issues


def create(instance: InstanceSettings) -> GithubProvider:
    require_external_disclosure(instance)
    base = base_url(instance, DEFAULT_BASE)
    policy = require_scope_admits(instance, base)
    adapter = instance.settings.get("adapter_settings", {})
    token = instance.secret is not None
    return GithubProvider(
        base=base,
        categories=("software", "technical") if token else ("software",),
        fetcher=OutboundFetcher(
            policy, max_bytes=int(instance.limits["max_download_bytes"]), resolver=instance.resolver
        ),
        pacer=Pacer(interval_seconds(adapter, TOKEN_INTERVAL_MS if token else ANONYMOUS_INTERVAL_MS)),
        secret=instance.secret,
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
