"""The pubmed provider (PC-019): ESearch then ESummary, keys in the body, partial summaries."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.discovery import pubmed
from grenslan.providers.contract import Discovery, Metadata

from discovery_fixtures import context, instance, no_pause, ok, request, scripted, started, status

pytestmark = pytest.mark.gate("F-G09")


def searched(*ids: str, count: int | None = None) -> dict[str, Any]:
    return {
        "header": {"type": "esearch", "version": "0.3"},
        "esearchresult": {
            "count": str(len(ids) if count is None else count),
            "retmax": str(len(ids)),
            "idlist": list(ids),
        },
    }


def summary(pmid: str, **overrides: Any) -> dict[str, Any]:
    return {
        "uid": pmid,
        "pubdate": "2024 Mar 1",
        "sortpubdate": "2024/03/01 00:00",
        "source": "Phys Rev B",
        "fulljournalname": "Physical review. B",
        "title": "Thermal conductivity of graphene.",
        "authors": [{"name": "Lovelace A", "authtype": "Author"}, {"name": "Turing A", "authtype": "Author"}],
        "pubtype": ["Journal Article", "Review"],
        "articleids": [{"idtype": "pubmed", "value": pmid}, {"idtype": "doi", "value": f"10.1000/{pmid}"}],
        **overrides,
    }


def summaries(*records: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"uids": [record["uid"] for record in records]}
    result.update({record["uid"]: record for record in records})
    return {"header": {"type": "esummary", "version": "0.3"}, "result": result}


async def provider(**kwargs: Any) -> pubmed.PubmedProvider:
    created = no_pause(pubmed.create(instance("eutils.ncbi.nlm.nih.gov", **kwargs)))
    return await started(created)  # type: ignore[return-value]


async def test_a_search_is_two_posts_without_the_query_in_any_url() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(searched("111", "222")), ok(summaries(summary("111"), summary("222"))))
    outcome = await searcher.search(request(max_results=5), context())
    assert outcome.outcome == "completed"
    first, second = fetcher.sent
    assert (first.method, first.url) == ("POST", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
    assert first.form == {
        "db": "pubmed",
        "term": "graphene thermal conductivity",
        "retmode": "json",
        "retstart": "0",
        "retmax": "5",
        "sort": "relevance",
    }
    assert (second.method, second.path) == ("POST", "/entrez/eutils/esummary.fcgi")
    assert second.form == {"db": "pubmed", "id": "111,222", "retmode": "json"}
    assert all("graphene" not in sent.url for sent in fetcher.sent)


async def test_summaries_become_records_in_search_order() -> None:
    searcher = await provider()
    scripted(searcher, ok(searched("222", "111")), ok(summaries(summary("111"), summary("222"))))
    items = (await searcher.search(request(), context())).value.items  # type: ignore[union-attr]
    assert [item.url for item in items] == [
        "https://pubmed.ncbi.nlm.nih.gov/222/",
        "https://pubmed.ncbi.nlm.nih.gov/111/",
    ]
    assert items[0] == Discovery(
        original_rank=1,
        url="https://pubmed.ncbi.nlm.nih.gov/222/",
        title="Thermal conductivity of graphene.",
        category_metadata=(
            ("identifier", "PMID:222"),
            ("doi", "10.1000/222"),
            ("journal", "Physical review. B"),
            ("publication_type", "Journal Article; Review"),
        ),
        metadata=Metadata(authors=("Lovelace A", "Turing A"), published_at="2024-03-01"),
    )


async def test_the_api_key_and_operator_identity_travel_in_the_body() -> None:
    searcher = await provider(
        secret=lambda: "ncbi-fixture-key", adapter={"tool": "grenslan", "email": "ops@example.org"}
    )
    fetcher = scripted(searcher, ok(searched("111")), ok(summaries(summary("111"))))
    await searcher.search(request(), context())
    for sent in fetcher.sent:
        assert sent.form["api_key"] == "ncbi-fixture-key"
        assert (sent.form["tool"], sent.form["email"]) == ("grenslan", "ops@example.org")
        assert "ncbi-fixture-key" not in sent.url
        assert sent.credential is None


def test_pacing_depends_on_the_key() -> None:
    assert pubmed.create(instance("eutils.ncbi.nlm.nih.gov"))._pacer.interval == 0.334
    keyed = pubmed.create(instance("eutils.ncbi.nlm.nih.gov", secret=lambda: "k"))
    assert keyed._pacer.interval == 0.1


async def test_dates_use_the_publication_date_with_open_bounds_filled() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(searched()))
    outcome = await searcher.search(request(date_to="2020-06-30"), context())
    form = fetcher.sent[0].form
    assert (form["datetype"], form["mindate"], form["maxdate"]) == ("pdat", "1800/01/01", "2020/06/30")
    assert [(c.name, c.status) for c in outcome.value.constraints] == [("date_to", "provider_applied")]  # type: ignore[union-attr]


async def test_no_ids_means_no_summary_request_and_no_continuation() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(searched()))
    outcome = await searcher.search(request(), context())
    assert outcome.outcome == "completed"
    assert outcome.value.items == ()  # type: ignore[union-attr]
    assert len(fetcher.sent) == 1


async def test_paging_follows_retstart_up_to_the_count() -> None:
    searcher = await provider()
    fetcher = scripted(
        searcher,
        ok(searched("1", "2", count=3)),
        ok(summaries(summary("1"), summary("2"))),
        ok(searched("3", count=3)),
        ok(summaries(summary("3"))),
    )
    first = await searcher.search(request(max_results=2), context())
    assert first.value.continuation == "o2"  # type: ignore[union-attr]
    second = await searcher.search(request(max_results=2, continuation="o2"), context())
    assert fetcher.sent[2].form["retstart"] == "2"
    assert second.value.items[0].original_rank == 3  # type: ignore[union-attr]
    assert second.value.continuation is None  # type: ignore[union-attr]


async def test_missing_summaries_make_a_partial_result() -> None:
    searcher = await provider()
    gone = {"uid": "222", "error": "cannot get document summary"}
    scripted(searcher, ok(searched("111", "222")), ok(summaries(summary("111"), gone)))
    outcome = await searcher.search(request(), context())
    assert outcome.outcome == "partial"
    assert [item.url for item in outcome.value.items] == ["https://pubmed.ncbi.nlm.nih.gov/111/"]  # type: ignore[union-attr]
    assert outcome.issues[0].message == "PubMed returned no summary for 1 result(s)"


async def test_invalid_ids_from_the_provider_are_ignored() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(searched("111", "../x", "0")), ok(summaries(summary("111"))))
    await searcher.search(request(), context())
    assert fetcher.sent[1].form["id"] == "111"


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (ok({"esearchresult": {"ERROR": "Invalid query"}}), "invalid_request"),
        (ok({"error": "API rate limit exceeded"}), "provider_unavailable"),
        (status(429, {"error": "API rate limit exceeded", "count": "11"}), "rate_limited"),
        (ok(b"<html>not json</html>"), "provider_unavailable"),
    ],
)
async def test_search_errors(reply: Any, code: str) -> None:
    searcher = await provider()
    scripted(searcher, reply)
    outcome = await searcher.search(request(), context())
    assert (outcome.outcome, outcome.issues[0].code) == ("failed", code)


def test_the_ncbi_notice_is_declared() -> None:
    (capability,) = pubmed.create(instance("eutils.ncbi.nlm.nih.gov")).describe().capabilities
    assert pubmed.NCBI_NOTICE in capability.limitations
    assert "https://www.ncbi.nlm.nih.gov/home/about/policies/" in pubmed.NCBI_NOTICE
