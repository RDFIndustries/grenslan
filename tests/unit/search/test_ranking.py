"""Merging and ordering (AD-372, AD-373, TC-012, PC-017): F-G08."""

from __future__ import annotations

import datetime
from fractions import Fraction

import pytest

from grenslan.search.ranking import RRF_K, Attribution, Candidate, merge, order

pytestmark = pytest.mark.gate("F-G08")


def c(provider: str, rank: int, key: str, published: str | None = None, **record: object) -> Candidate:
    date = datetime.date.fromisoformat(published) if published else None
    return Candidate(key, provider, rank, (), {"url": key, **record}, date)


def keys(entries: list) -> list[str]:  # type: ignore[type-arg]
    return [entry.key for entry in entries]


A = [c("a", 1, "u1"), c("a", 2, "u2"), c("a", 3, "u3")]
B = [c("b", 1, "u3"), c("b", 2, "u4"), c("b", 3, "u1")]


def test_a_single_provider_keeps_its_exact_order() -> None:
    entries = merge([("a", [c("a", 1, "z"), c("a", 2, "m"), c("a", 5, "a")])])
    assert keys(order(entries, "provider_order")) == ["z", "m", "a"]


def test_provider_order_across_providers_places_each_url_where_it_first_appeared() -> None:
    assert keys(order(merge([("a", A), ("b", B)]), "provider_order")) == ["u1", "u2", "u3", "u4"]
    assert keys(order(merge([("b", B), ("a", A)]), "provider_order")) == ["u3", "u4", "u1", "u2"]


def test_relevance_is_reciprocal_rank_fusion_over_rank_positions() -> None:
    entries = {entry.key: entry for entry in merge([("a", A), ("b", B)])}
    assert entries["u1"].score == Fraction(1, RRF_K + 1) + Fraction(1, RRF_K + 3)
    assert entries["u3"].score == Fraction(1, RRF_K + 3) + Fraction(1, RRF_K + 1)
    assert entries["u2"].score == Fraction(1, RRF_K + 2)
    # u1 and u3 tie exactly; the earliest selected provider's placement decides: u1 came first from "a".
    assert keys(order(list(entries.values()), "relevance")) == ["u1", "u3", "u2", "u4"]


def test_ties_are_broken_by_provider_position_then_rank_then_key() -> None:
    entries = merge([("a", [c("a", 1, "x")]), ("b", [c("b", 1, "y")]), ("c", [c("c", 1, "w"), c("c", 1, "v")])])
    assert keys(order(entries, "relevance")) == ["x", "y", "v", "w"]


def test_ordering_is_deterministic_whatever_the_input_order_of_entries() -> None:
    entries = merge([("a", A), ("b", B)])
    assert keys(order(entries, "relevance")) == keys(order(list(reversed(entries)), "relevance"))


def test_merged_results_keep_every_attribution_and_rank() -> None:
    merged = {entry.key: entry for entry in merge([("a", A), ("b", B)])}
    assert merged["u1"].attribution == [Attribution("a", 1), Attribution("b", 3)]
    assert merged["u4"].attribution == [Attribution("b", 2)]


def test_upstream_engines_each_get_an_attribution() -> None:
    candidate = Candidate("u", "s", 4, ("wikipedia", "duckduckgo"), {"url": "u"})
    (entry,) = merge([("s", [candidate])])
    assert entry.attribution == [Attribution("s", 4, "wikipedia"), Attribution("s", 4, "duckduckgo")]
    assert entry.score == Fraction(1, RRF_K + 4)  # one provider counts once, however many engines it used


def test_a_repeated_url_from_one_provider_counts_once_at_its_first_rank() -> None:
    (entry,) = merge([("a", [c("a", 2, "u"), c("a", 7, "u")])])
    assert entry.ranks == {"a": 2}
    assert entry.attribution == [Attribution("a", 2)]


def test_the_first_provider_supplies_fields_and_later_ones_only_fill_gaps() -> None:
    first = c("a", 1, "u", title="First title")
    second = c("b", 1, "u", "2026-03-01", title="Other title", snippet="from b")
    (entry,) = merge([("a", [first]), ("b", [second])])
    assert entry.record == {"url": "u", "title": "First title", "snippet": "from b"}
    assert entry.published == datetime.date(2026, 3, 1)


def test_recency_puts_newest_first_and_undated_results_last_in_relevance_order() -> None:
    entries = merge(
        [
            ("a", [c("a", 1, "old", "2020-01-01"), c("a", 2, "undated-1"), c("a", 3, "new", "2026-05-01")]),
            ("b", [c("b", 1, "undated-2"), c("b", 2, "mid", "2024-01-01")]),
        ]
    )
    # Undated results follow in relevance order: b's first result (1/61) before a's second (1/62).
    assert keys(order(entries, "recency")) == ["new", "mid", "old", "undated-2", "undated-1"]


def test_providers_are_never_weighted() -> None:
    """Swapping which provider returned what changes only the tie-break, never the scores."""
    first = {entry.key: entry.score for entry in merge([("a", A), ("b", B)])}
    second = {entry.key: entry.score for entry in merge([("b", A), ("a", B)])}
    assert first == second
