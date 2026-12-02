"""Cursors, retention and freshness for web_search (TC-015, AD-379, AD-408): F-G05, F-G12, F-G18."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.providers.contract import Discovery, Issue, SearchResult
from grenslan.search import web_search
from grenslan.search.cache import SearchCache
from grenslan.search.cursors import CursorState, CursorStore
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext

from fixture_providers import FixtureBehaviour
from search_fixtures import CALLER, searcher, urls

pytestmark = pytest.mark.gate("F-G12")


def d(rank: int, url: str) -> Discovery:
    return Discovery(original_rank=rank, url=url)


def caller(application: str = "app-a", user: str | None = "u1") -> InvocationContext:
    return InvocationContext(
        application_id=application, user_id=user, agent_id=None, instance_id=None, permissions=frozenset({"web_search"})
    )


PAGES = (
    (d(1, "https://a.test/1"), d(2, "https://a.test/2")),
    (d(3, "https://a.test/3"), d(4, "https://a.test/4")),
    (d(5, "https://a.test/5"),),
)
FRESHNESS_LIVE = {
    "name": "freshness",
    "status": "provider_applied",
    "provider": "alpha",
    "detail": "live observation at 2026-11-27T00:00:00Z",
}


def freshness(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in envelope["result"]["constraints"] if c["name"] == "freshness"]


def searched(search: Any, provider: str = "alpha") -> int:
    return len(search.calls[provider].requests)


# Cursors


async def test_a_cursor_continues_through_the_providers_pages_to_the_end() -> None:
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    first = await search(max_results=2)
    assert urls(first) == ["https://a.test/1", "https://a.test/2"]
    cursor = first["result"]["continuation"]
    assert cursor.startswith("cur_")
    second = await search(cursor=cursor, max_results=2)
    assert urls(second) == ["https://a.test/3", "https://a.test/4"]
    third = await search(cursor=second["result"]["continuation"], max_results=2)
    assert urls(third) == ["https://a.test/5"]
    assert "continuation" not in third["result"]
    assert [request.continuation for request in search.calls["alpha"].requests] == [None, "1", "2"]
    assert third["result"]["results"][0]["attribution"] == [{"provider": "alpha", "provider_rank": 5}]


async def test_results_already_fetched_are_returned_before_fetching_more() -> None:
    alpha = FixtureBehaviour(pages=((d(1, "https://a.test/1"), d(2, "https://a.test/2"), d(3, "https://a.test/3")),))
    beta = FixtureBehaviour(pages=((d(1, "https://b.test/1"), d(2, "https://b.test/2"), d(3, "https://a.test/2")),))
    search = await searcher({"alpha": alpha, "beta": beta})
    first = await search(max_results=3)
    second = await search(cursor=first["result"]["continuation"], max_results=3)
    returned = urls(first) + urls(second)
    assert len(returned) == len(set(returned)) == 5  # a.test/2 came from both providers and appears once
    assert [item["aggregated_rank"] for item in second["result"]["results"]] == [4, 5]
    assert (searched(search, "alpha"), searched(search, "beta")) == (1, 1)  # neither had a further page
    assert "continuation" not in second["result"]


async def test_a_provider_with_enough_waiting_results_is_not_asked_for_its_next_page() -> None:
    pages = (tuple(d(rank, f"https://a.test/{rank}") for rank in range(1, 5)), (d(5, "https://a.test/5"),))
    search = await searcher({"alpha": FixtureBehaviour(pages=pages)})
    first = await search(max_results=2)
    second = await search(cursor=first["result"]["continuation"], max_results=2)
    assert urls(second) == ["https://a.test/3", "https://a.test/4"]
    assert [request.continuation for request in search.calls["alpha"].requests] == [None]
    third = await search(cursor=second["result"]["continuation"], max_results=2)
    assert urls(third) == ["https://a.test/5"]
    assert [request.continuation for request in search.calls["alpha"].requests] == [None, "1"]


async def test_a_url_returned_on_an_earlier_page_is_not_returned_again() -> None:
    pages = ((d(1, "https://a.test/1"),), (d(2, "https://a.test/1"), d(3, "https://a.test/2")))
    search = await searcher({"alpha": FixtureBehaviour(pages=pages)})
    first = await search(max_results=1)
    second = await search(cursor=first["result"]["continuation"], max_results=5)
    assert urls(second) == ["https://a.test/2"]


async def test_a_cursor_may_be_presented_again_until_it_expires() -> None:
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    cursor = (await search(max_results=2))["result"]["continuation"]
    again = [urls(await search(cursor=cursor, max_results=2)) for _ in range(2)]
    assert again[0] == again[1] == ["https://a.test/3", "https://a.test/4"]
    search.clock.offset = 901
    expired = await search(cursor=cursor, max_results=2)
    assert expired["status"] == "failed"
    assert expired["issues"] == [
        {"code": "cursor_expired", "message": "the cursor has expired or is not valid for this caller"}
    ]


@pytest.mark.parametrize(
    "other",
    [caller(user="u2"), caller(application="app-b"), caller(user=None)],
    ids=["other-user", "other-application", "no-user"],
)
@pytest.mark.gate("F-G05")
async def test_another_callers_cursor_is_indistinguishable_from_an_unknown_one(other: InvocationContext) -> None:
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    cursor = (await search(max_results=2))["result"]["continuation"]
    stolen = await search(caller=other, cursor=cursor)
    guessed = await search(caller=other, cursor="cur_" + "A" * 32)
    assert stolen["status"] == guessed["status"] == "failed"
    assert stolen["issues"] == guessed["issues"]
    assert searched(search) == 1


@pytest.mark.parametrize(
    "changed",
    [{"query": "another query"}, {"category": "news"}, {"include_domains": ["a.test"]}, {"ranking": "recency"}],
)
async def test_a_cursor_continues_only_its_own_search(changed: dict[str, Any]) -> None:
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    cursor = (await search(max_results=2))["result"]["continuation"]
    envelope = await search(cursor=cursor, **changed)
    assert envelope["status"] == "failed"
    assert envelope["issues"][0]["code"] == "invalid_request"
    assert searched(search) == 1


async def test_a_cursor_request_may_repeat_parameters_and_change_page_size_and_freshness() -> None:
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    cursor = (await search(max_results=2, language="en"))["result"]["continuation"]
    envelope = await search(cursor=cursor, language="en", max_results=1, freshness="fresh_independent")
    assert envelope["status"] == "completed"
    assert urls(envelope) == ["https://a.test/3"]
    assert search.calls["alpha"].requests[1].language == "en"


async def test_pagination_stops_at_the_bound_for_one_search(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web_search, "MAX_RETURNED", 3)
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    first = await search(max_results=2)
    second = await search(cursor=first["result"]["continuation"], max_results=2)
    assert urls(second) == ["https://a.test/3"]
    assert "continuation" not in second["result"]
    assert second["issues"][-1] == {
        "code": "resource_limit",
        "message": "pagination stops after 3 results for one search",
    }


async def test_cursors_do_not_survive_a_restart() -> None:
    first = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    cursor = (await first(max_results=2))["result"]["continuation"]
    restarted = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    assert (await restarted(cursor=cursor))["issues"][0]["code"] == "cursor_expired"


async def test_results_omitted_for_size_come_on_the_next_page() -> None:
    page = tuple(d(rank, f"https://a.test/{rank}") for rank in range(1, 7))
    search = await searcher({"alpha": FixtureBehaviour(pages=(page,))})
    first = await search(max_results=6, execution={"max_output_bytes": 700})
    assert first["result"]["omitted"] is True
    shown = len(first["result"]["results"])
    assert 0 < shown < 6
    second = await search(cursor=first["result"]["continuation"], max_results=6)
    assert urls(first) + urls(second) == [f"https://a.test/{rank}" for rank in range(1, 7)]


def test_the_cursor_store_is_bounded_and_drops_the_oldest() -> None:
    store = CursorStore(lifetime_seconds=60, max_cursors=2)
    owner = ("app-a", None, None, None)
    state = CursorState(owner, {"query": "q"}, ("alpha",), {"alpha": None}, {}, frozenset(), 0)
    first, second, third = (store.issue(state) for _ in range(3))
    assert len(store) == 2
    assert store.resolve(first, owner) is None
    assert store.resolve(third, owner) is state
    assert len({first, second, third}) == 3


# Freshness and retention


async def test_default_freshness_searches_live_when_reuse_is_off() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])})
    await search()
    envelope = await search()
    assert searched(search) == 2
    assert freshness(envelope) == [FRESHNESS_LIVE]


async def test_default_freshness_reuses_results_within_the_operator_window() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])}, cache={"default_freshness_ms": 60_000})
    live = await search()
    search.clock.offset = 30
    reused = await search()
    assert searched(search) == 1
    assert reused["result"]["results"] == live["result"]["results"]
    (provenance,) = freshness(reused)
    assert provenance["status"] == "locally_applied"
    assert provenance["detail"] == "retained results observed at 2026-11-27T00:00:00Z, 30 s old"
    search.clock.offset = 61
    await search()
    assert searched(search) == 2


async def test_cache_only_serves_retained_results_without_searching() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])})
    live = await search()
    retained = await search(freshness="cache_only")
    assert searched(search) == 1
    assert retained["status"] == "completed"
    assert retained["result"]["results"] == live["result"]["results"]
    assert retained["result"]["freshness"] == "cache_only"
    assert freshness(retained)[0]["status"] == "locally_applied"


async def test_cache_only_with_nothing_retained_makes_no_live_search() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])})
    envelope = await search(freshness="cache_only")
    assert envelope["status"] == "failed"
    assert envelope["issues"] == [
        {
            "code": "not_found",
            "message": "no retained results are available for this search",
            "retryable": False,
            "provider": "alpha",
        }
    ]
    assert searched(search) == 0


async def test_cache_only_reports_each_provider_separately() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0]), "beta": FixtureBehaviour(results=PAGES[1])})
    await search(providers=["alpha"])
    envelope = await search(freshness="cache_only")
    assert envelope["status"] == "partial"
    assert urls(envelope) == ["https://a.test/1", "https://a.test/2"]
    assert {c["provider"]: c["status"] for c in freshness(envelope)} == {
        "alpha": "locally_applied",
        "beta": "unsupported",
    }
    assert (searched(search, "alpha"), searched(search, "beta")) == (1, 0)


@pytest.mark.parametrize("value", ["fresh_independent", "revalidate"])
async def test_fresh_and_revalidated_searches_never_reuse(value: str) -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])}, cache={"default_freshness_ms": 60_000})
    await search()
    envelope = await search(freshness=value)
    assert searched(search) == 2
    assert freshness(envelope) == [FRESHNESS_LIVE]
    assert envelope["result"]["freshness"] == value


async def test_a_revalidated_search_replaces_the_retained_result() -> None:
    behaviour = FixtureBehaviour(results=PAGES[0])
    search = await searcher({"alpha": behaviour})
    await search()
    behaviour.results = PAGES[1]
    await search(freshness="revalidate")
    assert urls(await search(freshness="cache_only")) == ["https://a.test/3", "https://a.test/4"]


@pytest.mark.gate("F-G05")
async def test_retained_results_are_private_to_the_caller_by_default() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])})
    await search()
    for other in (caller(user="u2"), caller(application="app-b")):
        assert (await search(caller=other, freshness="cache_only"))["status"] == "failed"
    assert (await search(caller=CALLER, freshness="cache_only"))["status"] == "completed"


@pytest.mark.gate("F-G05")
async def test_sharing_is_within_one_application_only() -> None:
    search = await searcher(
        {"alpha": FixtureBehaviour(results=PAGES[0])}, cache={"share_eligible_public_content": True}
    )
    await search()
    assert (await search(caller=caller(user="u2"), freshness="cache_only"))["status"] == "completed"
    assert (await search(caller=caller(application="app-b"), freshness="cache_only"))["status"] == "failed"


async def test_retained_results_expire_after_the_artifact_lifetime() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=PAGES[0])})
    await search()
    search.clock.offset = 3601
    assert (await search(freshness="cache_only"))["status"] == "failed"


async def test_incomplete_provider_results_are_not_retained() -> None:
    partial = FixtureBehaviour(
        results=PAGES[0], search_outcome="partial", search_issues=(Issue(code="network_error", message="engine down"),)
    )
    search = await searcher({"alpha": partial})
    await search()
    assert (await search(freshness="cache_only"))["status"] == "failed"


async def test_retained_pages_can_be_followed_with_cache_only() -> None:
    search = await searcher({"alpha": FixtureBehaviour(pages=PAGES)})
    first = await search(max_results=2)
    await search(cursor=first["result"]["continuation"], max_results=2)
    again = await search(max_results=2, freshness="cache_only")
    following = await search(cursor=again["result"]["continuation"], max_results=2, freshness="cache_only")
    assert urls(following) == ["https://a.test/3", "https://a.test/4"]
    assert searched(search) == 2


def test_the_cache_is_bounded_by_bytes_and_drops_the_oldest() -> None:
    def result(n: int) -> SearchResult:
        return SearchResult(items=(d(1, f"https://a.test/{n}"),), constraints=(), observed_at="2026-11-28T00:00:00Z")

    size = len(repr(result(1)).encode())
    cache = SearchCache(max_bytes=2 * size, retention_seconds=60, reuse_seconds=0, shared_within_application=False)
    for n in (1, 2, 3):
        cache.put(("k", n), result(n))
    assert cache.get(("k", 1)) is None
    assert cache.get(("k", 3)) is not None
    assert cache.size_bytes <= 2 * size
    oversized = SearchResult(items=(d(1, "https://a.test/" + "x" * 4 * size),), constraints=(), observed_at="x")
    cache.put(("k", 4), oversized)
    assert cache.get(("k", 4)) is None


def small_result() -> SearchResult:
    return SearchResult(items=(d(1, "https://a.test/1"),), constraints=(), observed_at="x")


def budgeted_cache(budget: ByteBudget) -> SearchCache:
    """A cache whose own limit is far above the budget, so only the budget can refuse or evict."""
    return SearchCache(
        max_bytes=10_000,
        retention_seconds=60,
        reuse_seconds=0,
        shared_within_application=False,
        budget=budget,
    )


def test_search_cache_evicts_its_own_entries_to_fit_the_shared_budget() -> None:
    size = len(repr(small_result()).encode())
    budget = ByteBudget(2 * size)
    cache = budgeted_cache(budget)
    for n in (1, 2, 3):
        cache.put(("k", n), small_result())
    assert cache.get(("k", 1)) is None
    assert cache.get(("k", 2)) is not None
    assert cache.get(("k", 3)) is not None
    assert budget.used == cache.size_bytes == 2 * size


def test_search_cache_never_takes_bytes_held_by_another_budget_user() -> None:
    size = len(repr(small_result()).encode())
    budget = ByteBudget(3 * size)
    external = 2 * size + 1
    assert budget.try_reserve(external)
    cache = budgeted_cache(budget)
    cache.put(("k", 1), small_result())
    assert cache.get(("k", 1)) is None
    assert budget.used == external
    budget.release(external)
    cache.put(("k", 1), small_result())
    assert cache.get(("k", 1)) is not None
    assert budget.used == size


def test_search_cache_releases_bytes_when_entries_expire() -> None:
    now = [0.0]
    budget = ByteBudget(10_000)
    cache = SearchCache(
        max_bytes=10_000,
        retention_seconds=60,
        reuse_seconds=0,
        shared_within_application=False,
        clock=lambda: now[0],
        budget=budget,
    )
    cache.put(("k", 1), SearchResult(items=(d(1, "https://a.test/1"),), constraints=(), observed_at="x"))
    assert budget.used > 0
    now[0] = 61.0
    assert cache.get(("k", 1)) is None
    assert budget.used == 0


def test_search_cache_keeps_its_entries_when_a_new_one_could_not_fit_after_dropping_them_all() -> None:
    size = len(repr(small_result()).encode())
    budget = ByteBudget(4 * size)
    cache = budgeted_cache(budget)
    cache.put(("k", 1), small_result())
    # Another holder takes all but the cache's one entry and less than one more entry's worth.
    external = 3 * size - 1
    assert budget.try_reserve(external)
    big = SearchResult(items=(d(1, "https://a.test/1"), d(2, "https://a.test/2")), constraints=(), observed_at="x")
    assert len(repr(big).encode()) > size + 1
    cache.put(("k", 2), big)
    assert cache.get(("k", 2)) is None
    assert cache.get(("k", 1)) is not None
    assert budget.used == external + size


def test_search_cache_gives_back_its_oldest_entries_when_the_budget_reclaims() -> None:
    size = len(repr(small_result()).encode())
    budget = ByteBudget(3 * size)
    cache = budgeted_cache(budget)
    for n in (1, 2, 3):
        cache.put(("k", n), small_result())
    assert budget.try_reserve_reclaiming(size + 1)
    assert cache.get(("k", 1)) is None
    assert cache.get(("k", 2)) is None
    assert cache.get(("k", 3)) is not None
    assert budget.used == cache.size_bytes + size + 1 == 2 * size + 1
