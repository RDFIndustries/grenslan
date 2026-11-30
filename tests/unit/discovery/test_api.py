"""The shared behaviour of the specialized discovery adapters (PC-019, PC-022, PC-023)."""

from __future__ import annotations

import itertools
import time
from collections.abc import Iterator
from typing import Any

import anyio
import pytest
from outbound_fixtures import FixtureServer, fixture_server

from grenslan.config.secrets import SecretUnavailable
from grenslan.discovery import api, arxiv, crossref, github, openalex, pubmed
from grenslan.discovery.api import (
    MAX_OFFSET,
    ApiFailure,
    OutboundFetcher,
    Pacer,
    PagePosition,
    Reply,
    http_url,
    iso_date,
    next_offset,
    offset_of,
    page_of,
    retry_seconds,
    take_page,
    text,
)
from grenslan.network.backend import system_resolver
from grenslan.network.errors import OutboundError
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import Category
from grenslan.providers.registry import ConfigurationProblem

from discovery_fixtures import (
    DISCLOSURE,
    _Cancellation,
    context,
    instance,
    lifecycle,
    request,
    scripted,
    started,
    status,
)

REPOSITORIES = {"total_count": 1, "incomplete_results": False, "items": [{"html_url": "https://github.com/a/b"}]}


def provider(**kwargs: Any) -> github.GithubProvider:
    return github.create(instance("api.github.com", **kwargs))


# Pacing


@pytest.mark.gate("F-G11")
async def test_requests_are_paced_one_at_a_time() -> None:
    pacer = Pacer(0.2)
    starts: list[float] = []

    async def one() -> None:
        async with pacer.slot(time.monotonic() + 5):
            starts.append(time.monotonic())
            await anyio.sleep(0.05)

    async with anyio.create_task_group() as tasks:
        for _ in range(3):
            tasks.start_soon(one)
    assert len(starts) == 3
    assert all(later - earlier >= 0.19 for earlier, later in itertools.pairwise(starts))


@pytest.mark.gate("F-G11")
async def test_pacing_that_would_pass_the_deadline_sends_nothing() -> None:
    pacer = Pacer(5)
    async with pacer.slot(time.monotonic() + 1):
        pass
    with pytest.raises(ApiFailure) as raised:
        async with pacer.slot(time.monotonic() + 1):
            raise AssertionError("must not be reached")
    assert (raised.value.issue.code, raised.value.outcome) == ("timeout", "timed_out")


@pytest.mark.gate("F-G11")
async def test_a_busy_provider_times_out_waiting_for_its_turn() -> None:
    pacer = Pacer(0)
    entered = anyio.Event()
    release = anyio.Event()

    async def hold() -> None:
        async with pacer.slot(time.monotonic() + 5):
            entered.set()
            await release.wait()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(hold)
        await entered.wait()
        with pytest.raises(ApiFailure, match="busy until the deadline"):
            async with pacer.slot(time.monotonic() + 0.1):
                pass
        release.set()


@pytest.mark.gate("F-G11")
async def test_a_blocked_pacer_refuses_with_the_remaining_wait() -> None:
    pacer = Pacer(0)
    pacer.block(30)
    with pytest.raises(ApiFailure) as raised:
        async with pacer.slot(time.monotonic() + 5):
            pass
    assert raised.value.issue.code == "rate_limited"
    assert 29_000 < (raised.value.issue.retry_after_ms or 0) <= 30_001


@pytest.mark.gate("F-G11")
async def test_a_pause_is_reported_at_once_even_while_another_request_runs() -> None:
    pacer = Pacer(0)
    entered = anyio.Event()
    release = anyio.Event()

    async def hold() -> None:
        async with pacer.slot(time.monotonic() + 5):
            entered.set()
            await release.wait()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(hold)
        await entered.wait()
        pacer.block(30)
        begun = time.monotonic()
        with pytest.raises(ApiFailure) as raised:
            async with pacer.slot(time.monotonic() + 5):
                pass
        assert time.monotonic() - begun < 1
        assert raised.value.issue.code == "rate_limited"
        release.set()


# Answers


@pytest.mark.parametrize(
    ("reply", "code", "retryable"),
    [
        (status(401), "unauthorized", False),
        (status(403), "access_restricted", False),
        (status(400), "invalid_request", False),
        (status(422), "invalid_request", False),
        (status(404), "provider_unavailable", False),
        (status(503), "provider_unavailable", True),
        (status(302, b"", ("Location", "https://elsewhere.test/")), "provider_unavailable", False),
    ],
)
@pytest.mark.gate("F-G09", "F-G10")
async def test_unsuccessful_answers_are_reported_by_class(reply: Reply, code: str, retryable: bool) -> None:
    searcher = await started(provider())
    fetcher = scripted(searcher, Reply(reply.status, reply.headers, b"secret provider detail"))
    outcome = await searcher.search(request(category="software"), context())
    assert outcome.outcome == "failed"
    (issue,) = outcome.issues
    assert (issue.code, issue.retryable) == (code, retryable)
    assert "secret provider detail" not in issue.message
    assert len(fetcher.sent) == 1


@pytest.mark.gate("F-G10")
async def test_a_rejected_token_is_distinguished_from_a_missing_one() -> None:
    searcher = await started(provider(secret=lambda: "t"))
    scripted(searcher, status(401))
    outcome = await searcher.search(request(category="software"), context())
    assert (outcome.issues[0].code, outcome.issues[0].message) == (
        "unauthorized",
        "the provider rejected the configured credential",
    )
    anonymous = await started(provider())
    scripted(anonymous, status(401))
    assert (await anonymous.search(request(category="software"), context())).issues[0].message == (
        "the provider requires a credential"
    )


@pytest.mark.gate("F-G10", "F-G11")
async def test_a_rate_limit_answer_pauses_further_requests() -> None:
    searcher = await started(provider())
    fetcher = scripted(searcher, status(429, b"", ("Retry-After", "120")))
    first = await searcher.search(request(category="software"), context())
    assert first.issues[0].code == "rate_limited"
    assert first.issues[0].retry_after_ms == 120_000
    second = await searcher.search(request(category="software"), context())
    assert second.issues[0].code == "rate_limited"
    assert 118_000 < (second.issues[0].retry_after_ms or 0) <= 120_001
    assert len(fetcher.sent) == 1  # nothing was sent during the pause


@pytest.mark.gate("F-G11")
async def test_a_rate_limit_without_a_retry_time_pauses_for_the_default() -> None:
    searcher = await started(provider())
    scripted(searcher, status(429))
    assert (await searcher.search(request(category="software"), context())).issues[0].retry_after_ms is None
    paused = await searcher.search(request(category="software"), context())
    assert paused.issues[0].retry_after_ms is not None
    assert paused.issues[0].retry_after_ms > (api.RATE_LIMIT_PAUSE_SECONDS - 2) * 1000


@pytest.mark.gate("F-G11")
def test_retry_after_accepts_seconds_and_http_dates() -> None:
    assert retry_seconds(Reply(429, (("Retry-After", "7"),), b"")) == 7
    assert (
        retry_seconds(Reply(429, (("Retry-After", "Wed, 21 Oct 2015 07:28:00 GMT"),), b""), clock=lambda: 1445412470)
        == 10
    )
    assert retry_seconds(Reply(429, (("Retry-After", "soon"),), b"")) is None
    assert retry_seconds(Reply(429, (), b"")) is None


# Lifecycle and credentials


@pytest.mark.gate("F-G14")
async def test_an_unreadable_credential_leaves_the_provider_unavailable() -> None:
    def unreadable() -> str:
        raise SecretUnavailable("the secret 'github_token' cannot be read")

    searcher = provider(secret=unreadable)
    outcome = await searcher.initialize(lifecycle())
    assert outcome.outcome == "failed"
    assert outcome.value is not None
    assert outcome.value.state == "unavailable"
    assert outcome.issues[0].message == "the provider's credential: the secret 'github_token' cannot be read"
    assert (await searcher.health(lifecycle())).state == "unavailable"


async def test_health_is_ready_after_initialization_without_probing() -> None:
    searcher = provider()
    fetcher = scripted(searcher)
    assert (await searcher.health(lifecycle())).state == "unavailable"
    await searcher.initialize(lifecycle())
    assert (await searcher.health(lifecycle())).state == "ready"
    assert fetcher.sent == []
    await searcher.shutdown(lifecycle())
    assert (await searcher.health(lifecycle())).state == "unavailable"
    assert not fetcher.started


@pytest.mark.gate("F-G14")
async def test_only_the_user_agent_identifies_the_request() -> None:
    searcher = await started(provider())
    fetcher = scripted(searcher, Reply(200, (), b'{"total_count": 0, "items": []}'))
    await searcher.search(request(category="software"), context())
    sent = fetcher.sent[0]
    assert sent.header("User-Agent") == api.USER_AGENT
    assert sent.credential is None
    names = {name.lower() for name, _ in sent.headers}
    assert names == {"user-agent", "accept", "x-github-api-version"}


# Requests that are refused before anything is sent


@pytest.mark.gate("F-G09")
async def test_requests_outside_the_provider_are_refused_without_sending() -> None:
    searcher = await started(provider())
    fetcher = scripted(searcher)
    wrong = await searcher.search(request(category="news"), context())
    assert wrong.issues[0].code == "unsupported_capability"
    cached = await searcher.search(request(category="software", freshness="cache_only"), context())
    assert cached.issues[0].code == "unsupported_capability"
    late = await searcher.search(request(category="software"), context(deadline=-1))
    assert late.outcome == "timed_out"
    invalid = await searcher.search(request(category="software", continuation="o5"), context())
    assert invalid.issues[0].code == "invalid_request"
    assert fetcher.sent == []


@pytest.mark.gate("F-G10", "F-G11")
async def test_a_slow_provider_times_out_and_a_cancelled_search_stops() -> None:
    searcher = await started(provider())
    scripted(searcher, status(200, REPOSITORIES), delay=5)
    slow = await searcher.search(request(category="software"), context(deadline=0.2))
    assert (slow.outcome, slow.issues[0].code) == ("timed_out", "timeout")

    cancellation = _Cancellation()

    async def cancel_soon() -> None:
        await anyio.sleep(0.1)
        cancellation.event.set()

    searcher = await started(provider())
    scripted(searcher, status(200, REPOSITORIES), delay=5)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(cancel_soon)
        stopped = await searcher.search(request(category="software"), context(cancellation=cancellation))
    assert (stopped.outcome, stopped.issues[0].code) == ("cancelled", "cancelled")


# Continuations


@pytest.mark.gate("F-G09")
def test_offset_continuations() -> None:
    assert offset_of(None) == 0
    assert offset_of("o20") == 20
    for invalid in ("o0", "o01", f"o{MAX_OFFSET}", "20", "o-1", "x20"):
        with pytest.raises(ApiFailure):
            offset_of(invalid)
    assert next_offset(0, 10, 10, None) == "o10"
    assert next_offset(0, 7, 10, None) is None  # a short page is the last
    assert next_offset(0, 10, 10, 10) is None  # nothing beyond the total
    assert next_offset(MAX_OFFSET - 10, 10, 10, None) is None


@pytest.mark.gate("F-G09")
def test_page_continuations_resume_within_or_after_a_page() -> None:
    first = page_of(None, 3)
    assert first == PagePosition(3, 1, 0)
    chosen, following = take_page(PagePosition(5, 1, 0), list("abcde"), 3, None)
    assert chosen == [(1, "a"), (2, "b"), (3, "c")]
    assert following == "n5p1s3"
    chosen, following = take_page(page_of(following, 3), list("abcde"), 3, None)
    assert chosen == [(4, "d"), (5, "e")]
    assert following == "n5p2s0"
    assert take_page(PagePosition(5, 2, 0), list("fg"), 5, None) == ([(6, "f"), (7, "g")], None)
    assert take_page(PagePosition(5, 1, 0), list("abcde"), 5, 5)[1] is None
    for invalid in ("n0p1s0", "n101p1s0", "n5p1s5", "n100p11s0", "p1s0"):
        with pytest.raises(ApiFailure):
            page_of(invalid, 5)


# Values from providers


def test_provider_values_are_checked() -> None:
    assert http_url("https://a.test/x") == "https://a.test/x"
    for bad in ("ftp://a.test/", "https://", "javascript:alert(1)", "https://a.test/ x", "https://u@a.test/", 5, None):
        assert http_url(bad) is None
    assert text("  a \n\t b  ") == "a b"
    assert text("a\x00b") == "a b"
    assert text("   ") is None
    assert text("abcdefgh", 5) == "abcd…"
    assert iso_date(2024, 2, 29) == "2024-02-29"
    assert iso_date(2024, 3) == "2024-03"
    assert iso_date(2023, 2, 29) is None
    assert iso_date("2024") is None
    assert iso_date(True) is None


# Configuration


@pytest.mark.gate("F-G13")
def test_the_network_scope_must_admit_the_api() -> None:
    with pytest.raises(ConfigurationProblem, match="does not admit"):
        github.create(
            instance("api.github.com", scope={"public_web": False, "allow_outbound_http": False, "destinations": []})
        )
    open_web = {"public_web": True, "allow_outbound_http": False, "destinations": []}
    assert github.create(instance("api.github.com", scope=open_web)) is not None


@pytest.mark.gate("F-G14")
def test_queries_may_be_sent_only_where_disclosure_allows() -> None:
    closed = {"allow_query": False, "allow_external": True}
    with pytest.raises(ConfigurationProblem, match="disclosure_scope"):
        github.create(instance("api.github.com", disclosure=closed))


@pytest.mark.gate("F-G14")
def test_a_credential_needs_a_disclosure_scope_allowing_credentials() -> None:
    no_credentials = {**DISCLOSURE, "allow_credentials": False}
    with pytest.raises(ConfigurationProblem, match="must allow credentials"):
        github.create(instance("api.github.com", disclosure=no_credentials, secret=lambda: "t"))
    assert github.create(instance("api.github.com", disclosure=no_credentials)) is not None


def test_a_shorter_interval_than_the_published_pace_is_refused() -> None:
    with pytest.raises(ConfigurationProblem, match="min_interval_ms"):
        github.create(instance("api.github.com", adapter={"min_interval_ms": 2000}))  # anonymous needs 6000
    assert github.create(instance("api.github.com", adapter={"min_interval_ms": 9000}))._pacer.interval == 9


def test_private_ca_references_are_refused() -> None:
    endpoint = {"endpoint": {"url": "https://api.github.com", "private_ca_ref": "ca"}}
    with pytest.raises(ConfigurationProblem, match="private CA"):
        github.create(instance("api.github.com", extra=endpoint))


# The outbound path


@pytest.fixture
def server() -> Iterator[FixtureServer]:
    with fixture_server() as running:
        yield running


def local_scope(server: FixtureServer) -> dict[str, Any]:
    return {
        "public_web": False,
        "allow_outbound_http": True,
        "destinations": [{"scheme": "http", "host": "127.0.0.1", "port": server.port, "allow_private_address": True}],
    }


@pytest.mark.gate("F-G14")
async def test_the_token_is_sent_to_the_api_origin_through_outbound_enforcement(server: FixtureServer) -> None:
    server.routes.responses["/search/repositories?q=grenslan&per_page=10&page=1"] = (
        200, [("Content-Type", "application/json")], b'{"total_count": 0, "incomplete_results": false, "items": []}',
    )  # fmt: skip
    endpoint = {"endpoint": {"url": f"http://127.0.0.1:{server.port}"}}
    searcher = github.create(
        instance("127.0.0.1", scope=local_scope(server), extra=endpoint, secret=lambda: "fixture-token")
    )
    await started(searcher)
    try:
        outcome = await searcher.search(request("grenslan", category="software"), context())
    finally:
        await searcher.shutdown(lifecycle())
    assert outcome.outcome == "completed", outcome.issues
    seen = server.routes.seen[-1]
    assert seen.headers["authorization"] == "Bearer fixture-token"
    assert seen.headers["x-github-api-version"] == github.API_VERSION


async def get(fetcher: OutboundFetcher, url: str) -> Reply:
    return await fetcher.fetch("GET", url, headers=(), body=None, credential=None, timeout=5)


@pytest.mark.gate("F-G14")
async def test_redirects_are_not_followed(server: FixtureServer) -> None:
    server.routes.responses["/moved"] = (302, [("Location", "/elsewhere")], b"")
    fetcher = OutboundFetcher(NetworkPolicy.from_scope(local_scope(server)), max_bytes=1000, resolver=system_resolver)
    await fetcher.start()
    try:
        with pytest.raises(ApiFailure, match="redirect, which is not followed") as raised:
            await get(fetcher, f"http://127.0.0.1:{server.port}/moved")
    finally:
        await fetcher.stop()
    assert raised.value.issue.code == "provider_unavailable"
    assert [seen.path for seen in server.routes.seen] == ["/moved"]


@pytest.mark.gate("F-G13")
async def test_oversized_answers_and_unapproved_destinations_are_refused(server: FixtureServer) -> None:
    server.routes.responses["/big"] = (200, [], b"x" * 2000)
    fetcher = OutboundFetcher(NetworkPolicy.from_scope(local_scope(server)), max_bytes=1000, resolver=system_resolver)
    await fetcher.start()
    try:
        with pytest.raises(ApiFailure) as big:
            await get(fetcher, f"http://127.0.0.1:{server.port}/big")
        with pytest.raises(ApiFailure) as denied:
            await get(fetcher, "https://elsewhere.test/")
    finally:
        await fetcher.stop()
    assert big.value.issue.code == "resource_limit"
    assert denied.value.issue.code == "access_restricted"


# Shared budget


@pytest.mark.parametrize(
    ("module", "host", "category"),
    [
        (arxiv, "export.arxiv.org", "academic"),
        (crossref, "api.crossref.org", "academic"),
        (pubmed, "eutils.ncbi.nlm.nih.gov", "academic"),
        (openalex, "api.openalex.org", "academic"),
        (github, "api.github.com", "software"),
    ],
)
async def test_every_request_carries_the_invocation_budget_handle(module: Any, host: str, category: Category) -> None:
    searcher = await started(module.create(instance(host)))
    fetcher = scripted(searcher, status(500), status(500))
    shared = context()
    await searcher.search(request(category=category), shared)
    assert fetcher.sent
    assert {sent.budget_handle for sent in fetcher.sent} == {shared.budget_handle}


@pytest.mark.gate("F-G11")
def test_an_exhausted_budget_is_a_resource_limit() -> None:
    failure = api._outbound_failure(OutboundError("budget", "the request's download budget is exhausted"))
    assert failure.issue.code == "resource_limit"
    assert failure.issue.retryable is False
