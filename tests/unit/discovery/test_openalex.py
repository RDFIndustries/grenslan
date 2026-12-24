"""The openalex provider (PC-019): requests, work interpretation, paging, budgets and the key."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.discovery import openalex
from grenslan.providers.contract import Discovery, Metadata

from discovery_fixtures import context, instance, no_pause, ok, request, scripted, started, status

pytestmark = pytest.mark.gate("F-G09")

WORK = {
    "id": "https://openalex.org/W2741809807",
    "doi": "https://doi.org/10.1000/xyz123",
    "display_name": "Thermal conductivity of graphene",
    "publication_date": "2024-03-01",
    "type": "article",
    "authorships": [{"author": {"display_name": "Ada Lovelace"}}, {"author": {}}, {"institutions": []}],
    "primary_location": {
        "landing_page_url": "https://journals.example.org/article/1",
        "license": "cc-by",
        "source": {"display_name": "Physical Review B"},
    },
    "abstract_inverted_index": {"We": [0], "measure": [1], "the": [2, 4], "conductivity": [3], "sample.": [5]},
    "relevance_score": 912.4,
}


def page(*works: dict[str, Any], count: int | None = None) -> dict[str, Any]:
    return {"meta": {"count": len(works) if count is None else count, "per_page": 25}, "results": list(works)}


async def provider(**kwargs: Any) -> openalex.OpenalexProvider:
    created = no_pause(openalex.create(instance("api.openalex.org", **kwargs)))
    return await started(created)  # type: ignore[return-value]


async def test_a_search_is_one_get_without_reranking() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(page(WORK)))
    outcome = await searcher.search(request(max_results=5), context())
    assert outcome.outcome == "completed"
    (sent,) = fetcher.sent
    assert (sent.method, sent.path) == ("GET", "/works")
    assert sent.query == {
        "search": "graphene thermal conductivity",
        "per_page": "5",
        "page": "1",
        "select": openalex.SELECT,
    }
    assert "rerank" not in sent.url
    assert "sort" not in sent.query
    assert sent.credential is None


async def test_works_become_records_of_supplied_metadata() -> None:
    searcher = await provider()
    scripted(searcher, ok(page(WORK)))
    (item,) = (await searcher.search(request(), context())).value.items  # type: ignore[union-attr]
    assert item == Discovery(
        original_rank=1,
        url="https://doi.org/10.1000/xyz123",
        title="Thermal conductivity of graphene",
        snippet="We measure the conductivity the sample.",
        category_metadata=(
            ("identifier", "W2741809807"),
            ("doi", "10.1000/xyz123"),
            ("journal", "Physical Review B"),
            ("publication_type", "article"),
            ("license", "cc-by"),
        ),
        metadata=Metadata(authors=("Ada Lovelace",), published_at="2024-03-01"),
    )


@pytest.mark.parametrize(
    ("fields", "url"),
    [
        ({"doi": None}, "https://journals.example.org/article/1"),
        ({"doi": None, "primary_location": None}, "https://openalex.org/W2741809807"),
        ({"doi": None, "primary_location": {}, "id": None}, None),
    ],
)
async def test_the_url_falls_back_from_doi_to_landing_page_to_openalex(fields: dict[str, Any], url: str | None) -> None:
    searcher = await provider()
    scripted(searcher, ok(page({**WORK, **fields})))
    items = (await searcher.search(request(), context())).value.items  # type: ignore[union-attr]
    assert [item.url for item in items] == ([url] if url else [])


def test_abstracts_are_rebuilt_only_from_their_opening_words() -> None:
    assert openalex.abstract_excerpt({"a": [0], "c": [2]}) == "a"  # stops at the first gap
    assert openalex.abstract_excerpt({"a": [0, True], "b": ["1", 1]}) == "a b"
    assert openalex.abstract_excerpt({"x": [5]}) is None
    assert openalex.abstract_excerpt("text") is None
    long = {f"w{i}": [i] for i in range(1000)}
    excerpt = openalex.abstract_excerpt(long)
    assert excerpt is not None
    assert len(excerpt) <= 500


async def test_dates_and_language_become_filters() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(page()), ok(page()))
    applied = await searcher.search(request(date_from="2020-01-01", date_to="2021-12-31", language="en-GB"), context())
    assert (
        fetcher.sent[0].query["filter"] == "from_publication_date:2020-01-01,to_publication_date:2021-12-31,language:en"
    )
    assert {c.name: c.status for c in applied.value.constraints} == {  # type: ignore[union-attr]
        "date_from": "provider_applied",
        "date_to": "provider_applied",
        "language": "provider_applied",
    }
    refused = await searcher.search(request(language="zh-Hant-TW-x"), context())
    assert "filter" not in fetcher.sent[1].query
    assert refused.value.constraints[0].status == "unsupported"  # type: ignore[union-attr]


async def test_paging_resumes_within_and_after_a_page() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(page(WORK, WORK, WORK, count=5)), ok(page(WORK, WORK, count=5)))
    first = await searcher.search(request(max_results=3), context())
    assert first.value.continuation == "n3p2s0"  # type: ignore[union-attr]
    second = await searcher.search(request(max_results=3, continuation="n3p2s0"), context())
    assert (fetcher.sent[1].query["page"], fetcher.sent[1].query["per_page"]) == ("2", "3")
    assert [item.original_rank for item in second.value.items] == [4, 5]  # type: ignore[union-attr]
    assert second.value.continuation is None  # type: ignore[union-attr]


async def test_the_key_is_a_bearer_credential_bound_to_the_api_origin() -> None:
    searcher = await provider(secret=lambda: "openalex-fixture-key")
    fetcher = scripted(searcher, ok(page()))
    await searcher.search(request(), context())
    credential = fetcher.sent[0].credential
    assert credential is not None
    assert credential.headers == (("Authorization", "Bearer openalex-fixture-key"),)
    assert "openalex-fixture-key" not in fetcher.sent[0].url
    assert "openalex-fixture-key" not in repr(credential)


async def test_a_spent_daily_budget_pauses_until_the_reset() -> None:
    searcher = await provider()
    spent = status(429, {"error": "Rate limit exceeded", "reason": "daily_budget"}, ("X-RateLimit-Reset", "3600"))
    fetcher = scripted(searcher, spent)
    outcome = await searcher.search(request(), context())
    assert outcome.issues[0].message == "the OpenAlex daily budget is spent"
    assert outcome.issues[0].retry_after_ms == 3_600_000
    again = await searcher.search(request(), context())
    assert again.issues[0].code == "rate_limited"
    assert len(fetcher.sent) == 1


async def test_a_per_second_limit_uses_retry_after() -> None:
    searcher = await provider()
    scripted(searcher, status(429, {"reason": "requests_per_second"}, ("Retry-After", "1")))
    outcome = await searcher.search(request(), context())
    assert (outcome.issues[0].message, outcome.issues[0].retry_after_ms) == ("the provider is rate limiting", 1000)


def test_the_citation_boost_is_disclosed() -> None:
    (capability,) = openalex.create(instance("api.openalex.org")).describe().capabilities
    assert any("citation" in limitation for limitation in capability.limitations)
    assert capability.constraints == ("date_from", "date_to", "language")
