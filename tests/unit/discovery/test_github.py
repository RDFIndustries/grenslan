"""The github provider (PC-019): repositories, code with a token, rate limits and partial results."""

from __future__ import annotations

import time
from typing import Any

import pytest

from grenslan.discovery import github
from grenslan.providers.contract import Discovery

from discovery_fixtures import context, instance, no_pause, ok, request, scripted, started, status

pytestmark = pytest.mark.gate("F-G09")

REPOSITORY = {
    "full_name": "octo/graphene",
    "html_url": "https://github.com/octo/graphene",
    "description": "Graphene   simulation\ntools",
    "license": {"spdx_id": "MIT"},
    "stargazers_count": 5000,
    "score": 1.0,
}
CODE = {
    "name": "conductivity.py",
    "path": "src/conductivity.py",
    "html_url": "https://github.com/octo/graphene/blob/abc/src/conductivity.py",
    "repository": {"full_name": "octo/graphene"},
}


def found(*items: dict[str, Any], total: int | None = None, incomplete: bool = False) -> dict[str, Any]:
    return {
        "total_count": len(items) if total is None else total,
        "incomplete_results": incomplete,
        "items": list(items),
    }


async def provider(**kwargs: Any) -> github.GithubProvider:
    created = no_pause(github.create(instance("api.github.com", **kwargs)))
    return await started(created)  # type: ignore[return-value]


async def test_repository_search_needs_no_token_and_requests_no_popularity_sort() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(found(REPOSITORY)))
    outcome = await searcher.search(request("graphene language:python", category="software", max_results=5), context())
    (sent,) = fetcher.sent
    assert (sent.method, sent.path) == ("GET", "/search/repositories")
    assert sent.query == {"q": "graphene language:python", "per_page": "5", "page": "1"}
    assert sent.header("X-GitHub-Api-Version") == "2026-03-10"
    assert sent.header("Accept") == "application/vnd.github+json"
    assert outcome.value is not None
    assert outcome.value.items == (
        Discovery(
            original_rank=1,
            url="https://github.com/octo/graphene",
            title="octo/graphene",
            snippet="Graphene simulation tools",
            category_metadata=(("repository", "octo/graphene"), ("license", "MIT")),
        ),
    )


async def test_without_a_token_code_search_is_not_offered() -> None:
    searcher = await provider()
    (capability,) = searcher.describe().capabilities
    assert capability.categories == ("software",)
    outcome = await searcher.search(request(category="technical"), context())
    assert outcome.issues[0].code == "unsupported_capability"


async def test_with_a_token_code_search_serves_the_technical_category() -> None:
    searcher = await provider(secret=lambda: "github-fixture-token")
    assert searcher.describe().capabilities[0].categories == ("software", "technical")
    fetcher = scripted(searcher, ok(found(CODE)))
    outcome = await searcher.search(request("conductivity repo:octo/graphene", category="technical"), context())
    sent = fetcher.sent[0]
    assert sent.path == "/search/code"
    assert sent.credential is not None
    assert sent.credential.headers == (("Authorization", "Bearer github-fixture-token"),)
    (item,) = outcome.value.items  # type: ignore[union-attr]
    assert (item.title, item.category_metadata) == (
        "octo/graphene: src/conductivity.py",
        (("repository", "octo/graphene"),),
    )


async def test_unasserted_licences_are_not_reported() -> None:
    searcher = await provider()
    scripted(
        searcher, ok(found({**REPOSITORY, "license": {"spdx_id": "NOASSERTION"}}, {**REPOSITORY, "license": None}))
    )
    items = (await searcher.search(request(category="software"), context())).value.items  # type: ignore[union-attr]
    assert [dict(item.category_metadata).get("license") for item in items] == [None, None]


async def test_an_incomplete_search_is_partial() -> None:
    searcher = await provider()
    scripted(searcher, ok(found(REPOSITORY, incomplete=True)))
    outcome = await searcher.search(request(category="software"), context())
    assert outcome.outcome == "partial"
    assert outcome.issues[0].code == "timeout"
    assert len(outcome.value.items) == 1  # type: ignore[union-attr]


async def test_paging_stops_at_the_total() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(found(REPOSITORY, REPOSITORY, total=3)), ok(found(REPOSITORY, total=3)))
    first = await searcher.search(request(category="software", max_results=2), context())
    assert first.value.continuation == "n2p2s0"  # type: ignore[union-attr]
    second = await searcher.search(request(category="software", max_results=2, continuation="n2p2s0"), context())
    assert fetcher.sent[1].query["page"] == "2"
    assert second.value.continuation is None  # type: ignore[union-attr]


async def test_long_queries_are_refused_without_sending() -> None:
    searcher = await provider()
    fetcher = scripted(searcher)
    outcome = await searcher.search(request("x" * 257, category="software"), context())
    assert outcome.issues[0].message == "GitHub accepts queries of at most 256 characters"
    assert fetcher.sent == []


async def test_a_spent_primary_limit_waits_for_the_reset() -> None:
    searcher = await provider()
    reset = str(int(time.time()) + 50)
    scripted(
        searcher,
        status(
            403, {"message": "API rate limit exceeded"}, ("x-ratelimit-remaining", "0"), ("x-ratelimit-reset", reset)
        ),
    )
    outcome = await searcher.search(request(category="software"), context())
    assert outcome.issues[0].code == "rate_limited"
    assert 48_000 <= (outcome.issues[0].retry_after_ms or 0) <= 51_000


async def test_a_secondary_limit_uses_retry_after() -> None:
    searcher = await provider()
    scripted(searcher, status(403, b"", ("retry-after", "30"), ("x-ratelimit-remaining", "12")))
    outcome = await searcher.search(request(category="software"), context())
    assert (outcome.issues[0].code, outcome.issues[0].retry_after_ms) == ("rate_limited", 30_000)


async def test_a_plain_refusal_is_access_restricted() -> None:
    searcher = await provider()
    scripted(searcher, status(403, {"message": "Forbidden"}, ("x-ratelimit-remaining", "12")))
    outcome = await searcher.search(request(category="software"), context())
    assert outcome.issues[0].code == "access_restricted"


def test_pacing_follows_the_search_limits() -> None:
    assert github.create(instance("api.github.com"))._pacer.interval == 6
    assert github.create(instance("api.github.com", secret=lambda: "t"))._pacer.interval == 2
