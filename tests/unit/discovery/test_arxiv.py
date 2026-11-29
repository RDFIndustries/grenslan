"""The arxiv provider (PC-019): requests, Atom interpretation, paging and refusals."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.discovery import arxiv
from grenslan.discovery.api import ApiFailure
from grenslan.providers.contract import Discovery, Metadata
from grenslan.providers.registry import ConfigurationProblem

from discovery_fixtures import context, instance, no_pause, ok, request, scripted, started, status

pytestmark = pytest.mark.gate("F-G09")


def entry(number: str, **overrides: str) -> str:
    fields = {
        "id": f"http://arxiv.org/abs/{number}v1",
        "title": "Thermal   conductivity of\n  graphene",
        "summary": "  We measure the thermal conductivity. ",
        "published": "2024-03-01T12:00:00Z",
        **overrides,
    }
    return f"""<entry>
    <id>{fields["id"]}</id>
    <updated>2024-03-02T00:00:00Z</updated>
    <published>{fields["published"]}</published>
    <title>{fields["title"]}</title>
    <summary>{fields["summary"]}</summary>
    <author><name>Ada Lovelace</name><arxiv:affiliation>Somewhere</arxiv:affiliation></author>
    <author><name> Alan Turing </name></author>
    <arxiv:doi>10.1000/xyz{number}</arxiv:doi>
    <arxiv:journal_ref>Phys. Rev. B 1 (2024)</arxiv:journal_ref>
    <link href="http://arxiv.org/abs/{number}v1" rel="alternate" type="text/html"/>
    <link title="pdf" href="http://arxiv.org/pdf/{number}v1" rel="related" type="application/pdf"/>
    <arxiv:primary_category term="cond-mat.mes-hall" scheme="http://arxiv.org/schemas/atom"/>
  </entry>"""


def feed(*entries: str, total: int | None = None, start: int = 0) -> bytes:
    count = len(entries) if total is None else total
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title type="html">ArXiv Query</title>
  <opensearch:totalResults>{count}</opensearch:totalResults>
  <opensearch:startIndex>{start}</opensearch:startIndex>
  <opensearch:itemsPerPage>{len(entries)}</opensearch:itemsPerPage>
  {"".join(entries)}
</feed>""".encode()


async def provider(**kwargs: Any) -> arxiv.ArxivProvider:
    created = arxiv.create(instance("export.arxiv.org", **kwargs))
    return await started(created)  # type: ignore[return-value]


async def test_a_search_is_one_post_with_the_terms_combined() -> None:
    searcher = await provider()
    fetcher = scripted(searcher, ok(feed(entry("2403.00001"))))
    outcome = await searcher.search(request("graphene thermal-conductivity, ti:noise", max_results=5), context())
    assert outcome.outcome == "completed"
    (sent,) = fetcher.sent
    assert (sent.method, sent.url) == ("POST", "https://export.arxiv.org/api/query")
    assert sent.form == {
        "search_query": "all:graphene AND all:thermal-conductivity AND all:ti AND all:noise",
        "start": "0",
        "max_results": "5",
        "sortBy": "relevance",
        "sortOrder": "descending",
    }
    assert "graphene" not in sent.url
    assert sent.credential is None


async def test_entries_become_records_of_supplied_metadata() -> None:
    searcher = await provider()
    scripted(searcher, ok(feed(entry("2403.00001"))))
    outcome = await searcher.search(request(), context())
    assert outcome.value is not None
    assert outcome.value.items == (
        Discovery(
            original_rank=1,
            url="http://arxiv.org/abs/2403.00001v1",
            title="Thermal conductivity of graphene",
            snippet="We measure the thermal conductivity.",
            category_metadata=(
                ("identifier", "arXiv:2403.00001v1"),
                ("doi", "10.1000/xyz2403.00001"),
                ("journal", "Phys. Rev. B 1 (2024)"),
            ),
            metadata=Metadata(authors=("Ada Lovelace", "Alan Turing"), published_at="2024-03-01T12:00:00Z"),
        ),
    )
    assert outcome.value.continuation is None


async def test_long_abstracts_are_passed_on_as_an_excerpt() -> None:
    searcher = await provider()
    scripted(searcher, ok(feed(entry("1", summary="word " * 400))))
    snippet = (await searcher.search(request(), context())).value.items[0].snippet  # type: ignore[union-attr]
    assert snippet is not None
    assert len(snippet) == 500
    assert snippet.endswith("…")


async def test_dates_are_applied_to_the_submission_date() -> None:
    searcher = no_pause(await provider())
    fetcher = scripted(searcher, ok(feed()), ok(feed()))
    both = await searcher.search(request(date_from="2024-01-01", date_to="2024-06-30"), context())
    assert fetcher.sent[0].form["search_query"].endswith(" AND submittedDate:[202401010000 TO 202406302359]")
    assert [(c.name, c.status) for c in both.value.constraints] == [  # type: ignore[union-attr]
        ("date_from", "provider_applied"),
        ("date_to", "provider_applied"),
    ]
    only_start = await searcher.search(request(date_from="2024-01-01"), context())
    assert fetcher.sent[1].form["search_query"].endswith("submittedDate:[202401010000 TO 299912312359]")
    assert [c.name for c in only_start.value.constraints] == ["date_from"]  # type: ignore[union-attr]


async def test_paging_follows_the_start_offset_up_to_the_total() -> None:
    searcher = no_pause(await provider())
    fetcher = scripted(
        searcher,
        ok(feed(entry("1"), entry("2"), total=3)),
        ok(feed(entry("3"), total=3, start=2)),
    )
    first = await searcher.search(request(max_results=2), context())
    assert first.value.continuation == "o2"  # type: ignore[union-attr]
    second = await searcher.search(request(max_results=2, continuation="o2"), context())
    assert fetcher.sent[1].form["start"] == "2"
    assert [item.original_rank for item in second.value.items] == [3]  # type: ignore[union-attr]
    assert second.value.continuation is None  # type: ignore[union-attr]


async def test_entries_without_a_usable_link_are_skipped_but_keep_their_rank() -> None:
    searcher = await provider()
    broken = entry("1", id="not a url").replace('href="http://arxiv.org/abs/1v1"', 'href="javascript:x"')
    scripted(searcher, ok(feed(broken, entry("2"))))
    items = (await searcher.search(request(), context())).value.items  # type: ignore[union-attr]
    assert [(item.original_rank, item.url) for item in items] == [(2, "http://arxiv.org/abs/2v1")]


async def test_an_error_feed_is_an_invalid_request() -> None:
    error = entry("x", id="http://arxiv.org/api/errors#incorrect_id_format_for_1234", title="Error")
    searcher = await provider()
    scripted(searcher, ok(feed(error)))
    outcome = await searcher.search(request(), context())
    assert (outcome.outcome, outcome.issues[0].code) == ("failed", "invalid_request")
    assert outcome.issues[0].message == "arXiv could not process the query"


@pytest.mark.parametrize(
    "body",
    [
        b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY x "y">]><feed xmlns="http://www.w3.org/2005/Atom"/>',
        b"<feed",
        b"\xff\xfe<\x00f\x00",
        b'<other xmlns="http://www.w3.org/2005/Atom"/>',
    ],
)
async def test_hostile_or_unexpected_xml_is_refused(body: bytes) -> None:
    searcher = await provider()
    scripted(searcher, ok(body))
    outcome = await searcher.search(request(), context())
    assert (outcome.outcome, outcome.issues[0].code) == ("failed", "provider_unavailable")


def test_document_type_declarations_are_refused_before_parsing() -> None:
    with pytest.raises(ApiFailure, match="document type"):
        arxiv.parse_xml(b'<!doctype x SYSTEM "file:///etc/passwd"><x/>')


async def test_a_query_without_terms_is_refused_without_sending() -> None:
    searcher = await provider()
    fetcher = scripted(searcher)
    outcome = await searcher.search(request("?? :: --"), context())
    assert outcome.issues[0].code == "invalid_request"
    assert fetcher.sent == []


async def test_a_server_error_is_retryable_unavailability() -> None:
    searcher = await provider()
    scripted(searcher, status(503))
    outcome = await searcher.search(request(), context())
    assert (outcome.issues[0].code, outcome.issues[0].retryable) == ("provider_unavailable", True)


def test_configuration() -> None:
    created = arxiv.create(instance("export.arxiv.org"))
    description = created.describe()
    (capability,) = description.capabilities
    assert capability.categories == ("academic", "technical")
    assert capability.constraints == ("date_from", "date_to")
    assert arxiv.ACKNOWLEDGEMENT in capability.limitations
    assert created._pacer.interval == 3
    with pytest.raises(ConfigurationProblem, match="does not use a credential"):
        arxiv.create(instance("export.arxiv.org", secret=lambda: "x"))
    with pytest.raises(ConfigurationProblem, match="min_interval_ms"):
        arxiv.create(instance("export.arxiv.org", adapter={"min_interval_ms": 1000}))
