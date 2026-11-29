"""The crossref provider (PC-019): requests, work interpretation, paging and the polite pool."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.discovery import crossref
from grenslan.providers.contract import Discovery, Metadata
from grenslan.providers.registry import ConfigurationProblem

from discovery_fixtures import context, instance, no_pause, ok, request, scripted, started

pytestmark = pytest.mark.gate("F-G09")

WORK = {
    "DOI": "10.1000/xyz123",
    "URL": "https://doi.org/10.1000/xyz123",
    "title": ["Thermal conductivity of graphene"],
    "author": [{"given": "Ada", "family": "Lovelace"}, {"name": "The Graphene Consortium"}, {"family": "Turing"}],
    "container-title": ["Physical Review B"],
    "issued": {"date-parts": [[2024, 3, 1]]},
    "type": "journal-article",
    "publisher": "American Physical Society",
    "abstract": "<jats:p>We <jats:italic>measure</jats:italic> the conductivity.</jats:p>",
    "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/", "content-version": "vor"}],
    "score": 41.2,
}


def works(*items: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    count = len(items) if total is None else total
    return {
        "status": "ok",
        "message-type": "work-list",
        "message": {"total-results": count, "items": list(items), "items-per-page": len(items)},
    }


async def provider(**kwargs: Any) -> crossref.CrossrefProvider:
    return await started(crossref.create(instance("api.crossref.org", **kwargs)))  # type: ignore[return-value]


async def test_a_search_is_one_get_with_selected_fields() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(works(WORK)))
    outcome = await searcher.search(request(max_results=5), context())
    assert outcome.outcome == "completed"
    (sent,) = fetcher.sent
    assert (sent.method, sent.path) == ("GET", "/works")
    assert sent.query == {
        "query": "graphene thermal conductivity",
        "rows": "5",
        "offset": "0",
        "select": crossref.SELECT,
    }
    assert sent.header("Accept") == "application/json"


async def test_works_become_records_of_supplied_metadata() -> None:
    searcher = await provider()
    scripted(searcher, ok(works(WORK)))
    outcome = await searcher.search(request(), context())
    assert outcome.value is not None
    assert outcome.value.items == (
        Discovery(
            original_rank=1,
            url="https://doi.org/10.1000/xyz123",
            title="Thermal conductivity of graphene",
            snippet="We measure the conductivity.",
            organization="American Physical Society",
            category_metadata=(
                ("doi", "10.1000/xyz123"),
                ("journal", "Physical Review B"),
                ("publication_type", "journal-article"),
                ("license", "https://creativecommons.org/licenses/by/4.0/"),
            ),
            metadata=Metadata(authors=("Ada Lovelace", "The Graphene Consortium", "Turing"), published_at="2024-03-01"),
        ),
    )


@pytest.mark.parametrize(
    ("issued", "expected"),
    [
        ({"date-parts": [[2024]]}, "2024"),
        ({"date-parts": [[2024, 2]]}, "2024-02"),
        ({"date-parts": [[2023, 2, 30]]}, None),
        ({"date-parts": [[None]]}, None),
        ({"date-parts": []}, None),
        ("2024", None),
    ],
)
async def test_partial_or_invalid_dates_are_kept_only_as_far_as_they_are_valid(issued: Any, expected: Any) -> None:
    searcher = await provider()
    scripted(searcher, ok(works({**WORK, "issued": issued})))
    item = (await searcher.search(request(), context())).value.items[0]  # type: ignore[union-attr]
    assert item.metadata is not None
    assert item.metadata.published_at == expected


async def test_works_without_a_url_are_skipped_and_odd_fields_ignored() -> None:
    odd = {"URL": "https://doi.org/10.1/odd", "title": "not a list", "author": "nobody", "license": {"URL": 1}}
    searcher = await provider()
    scripted(searcher, ok(works({"DOI": "10.1/none"}, odd, "not a work")))  # type: ignore[arg-type]
    items = (await searcher.search(request(), context())).value.items  # type: ignore[union-attr]
    assert [(item.original_rank, item.url, item.title) for item in items] == [(2, "https://doi.org/10.1/odd", None)]


async def test_dates_and_the_polite_pool_address_are_sent_as_parameters() -> None:
    searcher = await provider(adapter={"mailto": "ops@example.org"})
    fetcher = scripted(searcher, ok(works()))
    outcome = await searcher.search(request(date_from="2020-01-01", date_to="2021-12-31"), context())
    query = fetcher.sent[0].query
    assert query["filter"] == "from-pub-date:2020-01-01,until-pub-date:2021-12-31"
    assert query["mailto"] == "ops@example.org"
    assert {c.name: c.status for c in outcome.value.constraints} == {  # type: ignore[union-attr]
        "date_from": "provider_applied",
        "date_to": "provider_applied",
    }


async def test_paging_follows_the_offset() -> None:
    searcher = no_pause(await provider())
    fetcher = scripted(searcher, ok(works(WORK, WORK, total=3)), ok(works(WORK, total=3)))
    first = await searcher.search(request(max_results=2), context())
    assert first.value.continuation == "o2"  # type: ignore[union-attr]
    second = await searcher.search(request(max_results=2, continuation="o2"), context())
    assert fetcher.sent[1].query["offset"] == "2"
    assert second.value.items[0].original_rank == 3  # type: ignore[union-attr]
    assert second.value.continuation is None  # type: ignore[union-attr]


@pytest.mark.parametrize("payload", [{"status": "error"}, {"status": "ok", "message": {"items": "x"}}, []])
async def test_unexpected_answers_are_unavailability(payload: Any) -> None:
    searcher = await provider()
    scripted(searcher, ok(payload))
    outcome = await searcher.search(request(), context())
    assert (outcome.outcome, outcome.issues[0].code) == ("failed", "provider_unavailable")


def test_pacing_depends_on_the_pool() -> None:
    assert crossref.create(instance("api.crossref.org"))._pacer.interval == 1
    polite = crossref.create(instance("api.crossref.org", adapter={"mailto": "ops@example.org"}))
    assert polite._pacer.interval == 0.334
    with pytest.raises(ConfigurationProblem, match="at least 1000"):
        crossref.create(instance("api.crossref.org", adapter={"min_interval_ms": 500}))
    with pytest.raises(ConfigurationProblem, match="does not use a credential"):
        crossref.create(instance("api.crossref.org", secret=lambda: "x"))
