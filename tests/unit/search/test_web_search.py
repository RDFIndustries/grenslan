"""web_search through the dispatcher with fixture providers (TC-010 to TC-013, TC-015).

Every envelope here has passed the canonical output schema, because the
dispatcher validates it. Gates: F-G06 (replaceable provider), F-G07
(constraint dispositions), F-G08 (ordering and attribution), F-G10
(distinct outcomes).
"""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.providers.contract import ConstraintDisposition, Discovery, Issue, Metadata
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.search.urls import source_id
from grenslan.search.web_search import WebSearchHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import ArgumentLimits, DispatchKind, ToolDispatcher

from fixture_providers import FAILURE_DETAIL_TEXT, Calls, FixtureBehaviour, FixtureSet, fixture_config

REGISTRY = ToolRegistry.load()
CALLER = InvocationContext(
    application_id="app-a", user_id="u1", agent_id=None, instance_id=None, permissions=frozenset({"web_search"})
)


class Granted:
    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


def d(rank: int, url: str, **fields: Any) -> Discovery:
    return Discovery(original_rank=rank, url=url, **fields)


class Search:
    def __init__(self, providers: ProviderSet, fixtures: FixtureSet, limits: dict[str, int]) -> None:
        handler = WebSearchHandler(providers=providers, limits=limits)
        self.calls: dict[str, Calls] = fixtures.calls
        self.dispatcher = ToolDispatcher(
            REGISTRY,
            handlers={"web_search": handler},
            policy=Granted(),
            profile=frozenset({"web_search"}),
            max_request_bytes=65536,
            argument_limits=ArgumentLimits(max_string_chars=4096, max_array_items=64, max_depth=8),
        )

    async def __call__(self, **arguments: Any) -> dict[str, Any]:
        result = await self.dispatcher.invoke("web_search", {"query": "fixture query", **arguments}, CALLER)
        assert result.envelope is not None
        if result.kind is DispatchKind.OUTCOME:
            assert result.envelope["status"] != "failed" or result.envelope["issues"]
        return result.envelope


async def searcher(
    behaviours: dict[str, FixtureBehaviour], *, disabled: tuple[str, ...] = (), timeout_ms: int = 2000, **limits: int
) -> Search:
    fixtures = FixtureSet(behaviours=dict(behaviours))
    registry = ImplementationRegistry([fixtures.implementation()])
    config = validate_provider_config(
        fixture_config(*behaviours, disabled=disabled, timeout_ms=timeout_ms), registry.specs()
    )
    providers = await ProviderSet.start(config, registry)
    return Search(providers, fixtures, {**config.data["limits"], **limits})


def urls(envelope: dict[str, Any]) -> list[str]:
    return [item["url"] for item in envelope["result"]["results"]]


def constraint(envelope: dict[str, Any], name: str, provider: str | None = None) -> dict[str, Any]:
    found: list[dict[str, Any]] = [
        c for c in envelope["result"]["constraints"] if c["name"] == name and c.get("provider") == provider
    ]
    assert len(found) == 1
    return found[0]


ONE = (d(1, "https://a.test/1", title="One", snippet="first"), d(2, "https://a.test/2"), d(3, "https://a.test/3"))
TWO = (d(1, "https://a.test/3"), d(2, "https://b.test/x"), d(3, "https://a.test/1"))


# Ordering, attribution and normalization (F-G08)


async def test_one_provider_keeps_its_order_and_attribution() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE)})
    envelope = await search()
    assert envelope["status"] == "completed"
    result = envelope["result"]
    assert (result["ranking"], result["freshness"]) == ("provider_order", "default")
    assert urls(envelope) == ["https://a.test/1", "https://a.test/2", "https://a.test/3"]
    first = result["results"][0]
    assert first == {
        "source_id": source_id("https://a.test/1"),
        "url": "https://a.test/1",
        "title": "One",
        "snippet": "first",
        "attribution": [{"provider": "alpha", "provider_rank": 1}],
    }
    assert all("aggregated_rank" not in item for item in result["results"])


async def test_several_providers_default_to_relevance_and_merge_exact_duplicates() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": FixtureBehaviour(results=TWO)})
    envelope = await search()
    result = envelope["result"]
    assert result["ranking"] == "relevance"
    # /1 and /3 both score 1/61 + 1/63 (alpha placed /1 first); /2 and /x both score 1/62 (alpha is earlier).
    assert urls(envelope) == ["https://a.test/1", "https://a.test/3", "https://a.test/2", "https://b.test/x"]
    merged = result["results"][0]
    assert merged["attribution"] == [
        {"provider": "alpha", "provider_rank": 1},
        {"provider": "beta", "provider_rank": 3},
    ]
    assert [item["aggregated_rank"] for item in result["results"]] == [1, 2, 3, 4]


async def test_requested_provider_order_and_recency() -> None:
    dated = (
        d(1, "https://a.test/old", metadata=Metadata(published_at="2020-01-01")),
        d(2, "https://a.test/new", metadata=Metadata(published_at="2026-01-01")),
    )
    search = await searcher({"alpha": FixtureBehaviour(results=dated), "beta": FixtureBehaviour(results=TWO)})
    assert urls(await search(ranking="provider_order")) == [
        "https://a.test/old", "https://a.test/new", "https://a.test/3", "https://b.test/x", "https://a.test/1",
    ]  # fmt: skip
    recency = await search(ranking="recency")
    assert recency["result"]["ranking"] == "recency"
    assert urls(recency)[:2] == ["https://a.test/new", "https://a.test/old"]
    assert recency["result"]["results"][0]["published_at"] == "2026-01-01"


async def test_upstream_engines_are_attributed_individually() -> None:
    item = d(
        1, "https://a.test/", upstream_engine="wikipedia", category_metadata=(("upstream_engines", "wikipedia,brave"),)
    )
    envelope = await (await searcher({"alpha": FixtureBehaviour(results=(item,))}))()
    assert envelope["result"]["results"][0]["attribution"] == [
        {"provider": "alpha", "provider_rank": 1, "upstream_engine": "wikipedia"},
        {"provider": "alpha", "provider_rank": 1, "upstream_engine": "brave"},
    ]


async def test_an_alternate_provider_gives_the_same_public_form() -> None:
    """Replacing the provider changes attribution only, not the contract (F-G06)."""
    first = await (await searcher({"searxng_local": FixtureBehaviour(results=ONE)}))()
    second = await (await searcher({"other_engine": FixtureBehaviour(results=ONE)}))()

    def without_attribution(envelope: dict[str, Any]) -> list[dict[str, Any]]:
        return [{k: v for k, v in item.items() if k != "attribution"} for item in envelope["result"]["results"]]

    assert without_attribution(first) == without_attribution(second)
    assert first["result"]["results"][0]["attribution"] == [{"provider": "searxng_local", "provider_rank": 1}]


async def test_max_results_bounds_the_merged_list_and_reaches_each_provider() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": FixtureBehaviour(results=TWO)})
    envelope = await search(max_results=2)
    assert len(envelope["result"]["results"]) == 2
    assert [calls.requests[0].max_results for calls in search.calls.values()] == [2, 2]


async def test_max_results_above_the_operator_bound_is_reduced_and_reported() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE)}, max_items=2)
    envelope = await search(max_results=50)
    assert envelope["status"] == "completed"
    assert len(envelope["result"]["results"]) == 2
    assert envelope["issues"] == [
        {"code": "resource_limit", "message": "max_results was reduced to the configured maximum of 2"}
    ]
    assert search.calls["alpha"].requests[0].max_results == 2


async def test_the_default_result_count_is_ten() -> None:
    many = tuple(d(rank, f"https://a.test/{rank}") for rank in range(1, 16))
    search = await searcher({"alpha": FixtureBehaviour(results=many)})
    assert len((await search())["result"]["results"]) == 10


# Outcomes (F-G10)


async def test_an_empty_result_is_a_completed_search() -> None:
    envelope = await (await searcher({"alpha": FixtureBehaviour()}))()
    assert envelope["status"] == "completed"
    assert envelope["result"]["results"] == []
    assert envelope["issues"] == []


async def test_a_failed_provider_makes_the_result_partial_and_keeps_the_others_results() -> None:
    down = FixtureBehaviour(
        search_outcome="failed",
        search_issues=(Issue(code="rate_limited", message="slow down", retryable=True, retry_after_ms=3000),),
    )
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": down})
    envelope = await search()
    assert envelope["status"] == "partial"
    assert urls(envelope) == ["https://a.test/1", "https://a.test/2", "https://a.test/3"]
    assert envelope["issues"] == [
        {"code": "rate_limited", "message": "slow down", "retryable": True, "provider": "beta", "retry_after_ms": 3000}
    ]


async def test_a_partial_provider_makes_the_result_partial() -> None:
    partial = FixtureBehaviour(
        results=ONE, search_outcome="partial", search_issues=(Issue(code="network_error", message="engine x down"),)
    )
    envelope = await (await searcher({"alpha": partial}))()
    assert envelope["status"] == "partial"
    assert len(envelope["result"]["results"]) == 3
    assert envelope["issues"][0]["provider"] == "alpha"


async def test_every_provider_failing_is_a_failure_with_each_issue() -> None:
    fail = FixtureBehaviour(
        search_outcome="failed", search_issues=(Issue(code="provider_unavailable", message="down"),)
    )
    envelope = await (await searcher({"alpha": fail, "beta": fail}))()
    assert envelope["status"] == "failed"
    assert "result" not in envelope
    assert [issue["provider"] for issue in envelope["issues"]] == ["alpha", "beta"]


async def test_a_provider_that_overruns_the_deadline_is_timed_out_by_the_core() -> None:
    search = await searcher({"alpha": FixtureBehaviour(search_delay=30)})
    envelope = await search(execution={"timeout_ms": 50})
    assert envelope["status"] == "timed_out"
    assert envelope["issues"] == [
        {"code": "timeout", "message": "the provider did not answer in time", "retryable": True, "provider": "alpha"}
    ]
    assert search.calls["alpha"].contexts[0].cancellation.requested()


async def test_one_slow_provider_does_not_lose_the_others_results() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": FixtureBehaviour(search_delay=30)})
    envelope = await search(execution={"timeout_ms": 100})
    assert envelope["status"] == "partial"
    assert len(envelope["result"]["results"]) == 3
    assert envelope["issues"][0]["code"] == "timeout"


async def test_a_provider_exception_is_contained_without_its_text() -> None:
    envelope = await (await searcher({"alpha": FixtureBehaviour(search_raises=True)}))()
    assert envelope["status"] == "failed"
    assert envelope["issues"] == [
        {"code": "internal_error", "message": "the provider failed", "retryable": False, "provider": "alpha"}
    ]
    assert FAILURE_DETAIL_TEXT not in str(envelope)


async def test_a_provider_timed_out_outcome_is_reported_as_timed_out() -> None:
    late = FixtureBehaviour(search_outcome="timed_out", search_issues=(Issue(code="timeout", message="late"),))
    assert (await (await searcher({"alpha": late}))())["status"] == "timed_out"


# Selection


async def test_an_unserved_category_is_unsupported_and_no_provider_is_asked() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE)})
    envelope = await search(category="patents")
    assert envelope["status"] == "failed"
    assert envelope["issues"] == [
        {"code": "unsupported_capability", "message": "no configured provider serves the category 'patents'"}
    ]
    assert search.calls["alpha"].requests == []


async def test_a_declared_but_unavailable_category_is_provider_unavailable() -> None:
    down = FixtureBehaviour(initialize="fail", categories=("academic",))
    envelope = await (await searcher({"alpha": FixtureBehaviour(), "beta": down}))(category="academic")
    assert envelope["status"] == "failed"
    assert envelope["issues"][0]["code"] == "provider_unavailable"


async def test_only_providers_declaring_the_category_are_searched() -> None:
    academic = FixtureBehaviour(results=TWO, categories=("general", "academic"))
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": academic})
    envelope = await search(category="academic")
    assert {item["attribution"][0]["provider"] for item in envelope["result"]["results"]} == {"beta"}
    assert search.calls["alpha"].requests == []
    assert search.calls["beta"].requests[0].category == "academic"


async def test_named_providers_narrow_the_selection_in_route_order() -> None:
    search = await searcher(
        {"alpha": FixtureBehaviour(results=ONE), "beta": FixtureBehaviour(results=TWO), "gamma": FixtureBehaviour()}
    )
    envelope = await search(providers=["gamma", "alpha"])
    assert search.calls["beta"].requests == []
    assert envelope["result"]["ranking"] == "relevance"
    assert envelope["status"] == "completed"


async def test_an_unavailable_named_provider_is_reported_and_nothing_is_substituted() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": FixtureBehaviour(results=TWO)})
    envelope = await search(providers=["alpha", "nonexistent"])
    assert envelope["status"] == "completed"
    assert envelope["issues"] == [
        {
            "code": "provider_unavailable",
            "message": "the provider is not available for this search",
            "provider": "nonexistent",
        }
    ]
    assert search.calls["beta"].requests == []
    only = await search(providers=["nonexistent"])
    assert only["status"] == "failed"
    assert only["issues"][-1]["message"] == "none of the requested providers is available for this search"


async def test_disabled_providers_are_never_searched() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE), "beta": FixtureBehaviour()}, disabled=("beta",))
    envelope = await search(providers=["beta"])
    assert envelope["status"] == "failed"


# Constraints (F-G07)


async def test_provider_dispositions_are_reported_with_the_provider_name() -> None:
    behaviour = FixtureBehaviour(
        results=ONE,
        constraints=(
            ConstraintDisposition("language", "provider_applied"),
            ConstraintDisposition("safe_search", "provider_applied", "operator default"),
        ),
    )
    envelope = await (await searcher({"alpha": behaviour}))(language="en")
    assert constraint(envelope, "language", "alpha") == {
        "name": "language",
        "status": "provider_applied",
        "provider": "alpha",
    }
    assert constraint(envelope, "safe_search", "alpha")["detail"] == "operator default"


async def test_a_requested_constraint_the_provider_did_not_report_is_unsupported() -> None:
    envelope = await (await searcher({"alpha": FixtureBehaviour(results=ONE)}))(file_types=["pdf"], region="de")
    for name in ("file_types", "region"):
        assert constraint(envelope, name, "alpha") == {
            "name": name,
            "status": "unsupported",
            "provider": "alpha",
            "detail": "the provider did not report applying it",
        }


async def test_domain_constraints_are_applied_locally_including_subdomains() -> None:
    items = (
        d(1, "https://docs.example.org/a"),
        d(2, "https://example.org/b"),
        d(3, "https://notexample.org/c"),
        d(4, "https://private.example.org/d"),
    )
    search = await searcher({"alpha": FixtureBehaviour(results=items)})
    envelope = await search(include_domains=["Example.ORG."], exclude_domains=["private.example.org"])
    assert urls(envelope) == ["https://docs.example.org/a", "https://example.org/b"]
    for name in ("include_domains", "exclude_domains"):
        assert constraint(envelope, name) == {
            "name": name,
            "status": "locally_applied",
            "detail": "applied to the results the providers returned",
        }
        assert constraint(envelope, name, "alpha")["status"] == "unsupported"
    assert search.calls["alpha"].requests[0].include_domains == ("Example.ORG.",)


async def test_ip_address_domains_match_exactly() -> None:
    items = (d(1, "https://[2001:db8::1]/a"), d(2, "https://192.0.2.7/b"), d(3, "https://a.test/c"))
    envelope = await (await searcher({"alpha": FixtureBehaviour(results=items)}))(
        include_domains=["2001:DB8:0::1", "[192.0.2.7]"]
    )
    assert urls(envelope) == ["https://[2001:db8::1]/a", "https://192.0.2.7/b"]
    suffix = await (await searcher({"alpha": FixtureBehaviour(results=items)}))(include_domains=["0.2.7"])
    assert urls(suffix) == []


async def test_date_constraints_keep_undated_results_and_say_so() -> None:
    items = (
        d(1, "https://a.test/in", metadata=Metadata(published_at="2025-06-01")),
        d(2, "https://a.test/before", metadata=Metadata(published_at="2024-12-31")),
        d(3, "https://a.test/undated"),
        d(4, "https://a.test/after", metadata=Metadata(published_at="2026-01-01T00:00:00Z")),
    )
    envelope = await (await searcher({"alpha": FixtureBehaviour(results=items)}))(
        date_from="2025-01-01", date_to="2025-12-31"
    )
    assert urls(envelope) == ["https://a.test/in", "https://a.test/undated"]
    for name in ("date_from", "date_to"):
        found = constraint(envelope, name)
        assert found["status"] == "partially_applied"
        assert "1 result(s) without a publication date were kept" in found["detail"]


async def test_date_constraints_over_fully_dated_results_are_locally_applied() -> None:
    items = (d(1, "https://a.test/in", metadata=Metadata(published_at="2025-06-01")),)
    envelope = await (await searcher({"alpha": FixtureBehaviour(results=items)}))(date_from="2025-01-01")
    assert constraint(envelope, "date_from")["status"] == "locally_applied"
    assert [c["name"] for c in envelope["result"]["constraints"] if "provider" not in c] == ["date_from"]


@pytest.mark.parametrize(
    ("arguments", "location"),
    [
        ({"include_domains": ["https://example.org/"]}, "/include_domains/0"),
        ({"exclude_domains": ["ok.test", "bad domain"]}, "/exclude_domains/1"),
        ({"include_domains": ["example.org:443"]}, "/include_domains/0"),
        ({"include_domains": ["*.example.org"]}, "/include_domains/0"),
        ({"date_from": "2026-02-01", "date_to": "2026-01-01"}, "/date_from"),
    ],
)
async def test_invalid_constraints_are_rejected_before_any_search(arguments: dict[str, Any], location: str) -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE)})
    envelope = await search(**arguments)
    assert envelope["status"] == "failed"
    assert envelope["issues"][0]["code"] == "invalid_request"
    assert envelope["issues"][0]["message"].startswith(location + ":")
    assert search.calls["alpha"].requests == []


# What the provider receives


async def test_the_provider_receives_the_normalized_request_and_bounded_context() -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE)}, timeout_ms=1500)
    await search(
        language="de", region="DE", safe_search="off", file_types=["pdf"], freshness="fresh_independent",
        execution={"timeout_ms": 60_000, "max_download_bytes": 1000},
    )  # fmt: skip
    (request,) = search.calls["alpha"].requests
    assert (request.query, request.category, request.language, request.region) == (
        "fixture query",
        "general",
        "de",
        "DE",
    )
    assert (request.safe_search, request.file_types, request.freshness) == ("off", ("pdf",), "fresh_independent")
    (context,) = search.calls["alpha"].contexts
    assert context.provider_id == "alpha"
    assert context.limits.max_download_bytes == 1000
    assert context.operation_id is None
    assert context.resource_scope == ()


async def test_the_provider_deadline_is_the_lowest_of_request_global_and_instance_limits() -> None:
    import time

    search = await searcher({"alpha": FixtureBehaviour(results=ONE)}, timeout_ms=1500)
    before = time.monotonic()
    await search(execution={"timeout_ms": 60_000})
    remaining = search.calls["alpha"].contexts[0].deadline_monotonic - before
    assert 1.0 < remaining <= 1.6


# Explicit limitations


async def test_retrieval_is_reported_unsupported_with_discovery_kept_as_partial() -> None:
    envelope = await (await searcher({"alpha": FixtureBehaviour(results=ONE)}))(
        retrieve={"max_sources": 2, "representation": "text"}
    )
    assert envelope["status"] == "partial"
    assert len(envelope["result"]["results"]) == 3
    assert "retrieved" not in envelope["result"]
    assert envelope["issues"][-1]["code"] == "unsupported_capability"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"execution": {"mode": "async"}}, "asynchronous execution"),
        ({"cursor": "opaque"}, "continuation cursors"),
        ({"freshness": "cache_only"}, "cache_only performs no live search"),
    ],
)
async def test_not_yet_available_requests_are_refused_without_searching(
    arguments: dict[str, Any], message: str
) -> None:
    search = await searcher({"alpha": FixtureBehaviour(results=ONE)})
    envelope = await search(**arguments)
    assert envelope["status"] == "failed"
    assert envelope["issues"][0]["code"] == "unsupported_capability"
    assert message in envelope["issues"][0]["message"]
    assert search.calls["alpha"].requests == []


async def test_results_beyond_the_output_limit_are_omitted_and_reported() -> None:
    many = tuple(d(rank, f"https://a.test/{rank}", snippet="x" * 200) for rank in range(1, 21))
    search = await searcher({"alpha": FixtureBehaviour(results=many)})
    envelope = await search(max_results=20, execution={"max_output_bytes": 2000})
    assert envelope["status"] == "partial"
    result = envelope["result"]
    assert result["omitted"] is True
    assert 0 < len(result["results"]) < 20
    assert urls(envelope) == [f"https://a.test/{rank}" for rank in range(1, len(result["results"]) + 1)]
    assert envelope["issues"][-1]["code"] == "resource_limit"
