"""Merging and ordering results from several providers (AD-372, AD-373, TC-012, PC-017, PC-018).

Results are merged only when their URLs are the same under the conservative
comparison key (:mod:`grenslan.search.urls`). A merged result keeps every
provider's attribution and original rank. Being returned by several providers
is not independent corroboration, and nothing here treats it as such beyond
the relevance arithmetic that is documented below.

Ordering modes:

- ``provider_order``: each provider's own order, providers taken in the
  selected order; a URL already placed by an earlier provider keeps that
  place.
- ``relevance``: reciprocal rank fusion over rank positions only. Each
  provider that returned the URL contributes ``1 / (RRF_K + rank)``. There is
  no provider weighting, no popularity, trust or source-reputation input,
  and provider scores are not used, since they are not comparable across
  providers. Relevance is not factual reliability.
- ``recency``: newest publication date first; results without a date follow,
  in relevance order.

Every tie is broken by the earliest selected provider, then that provider's
rank, then the comparison key, so the order is fully deterministic.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Literal

Ranking = Literal["provider_order", "relevance", "recency"]

RRF_K = 60
"""The reciprocal rank fusion constant, from Cormack, Clarke and Büttcher (SIGIR 2009)."""


@dataclass(frozen=True, slots=True)
class Attribution:
    provider: str
    provider_rank: int
    upstream_engine: str | None = None

    def to_wire(self) -> dict[str, Any]:
        wire: dict[str, Any] = {"provider": self.provider, "provider_rank": self.provider_rank}
        if self.upstream_engine is not None:
            wire["upstream_engine"] = self.upstream_engine
        return wire


@dataclass(frozen=True, slots=True)
class Candidate:
    """One provider's result, already normalized."""

    key: str
    provider: str
    provider_rank: int
    upstream_engines: tuple[str, ...]
    record: dict[str, Any]
    published: datetime.date | None = None
    hosts: tuple[str, ...] = ()
    """The hosts domain constraints are matched against; the key's host when empty."""


@dataclass(slots=True)
class Merged:
    key: str
    record: dict[str, Any]
    published: datetime.date | None
    first: tuple[int, int]
    """(selected provider position, provider rank) of the earliest provider that returned the URL."""
    ranks: dict[str, int] = field(default_factory=dict)
    """Each provider's best rank for the URL, used for relevance."""
    attribution: list[Attribution] = field(default_factory=list)

    @property
    def score(self) -> Fraction:
        return sum((Fraction(1, RRF_K + rank) for rank in self.ranks.values()), Fraction(0))


def merge(results: Sequence[tuple[str, Sequence[Candidate]]]) -> list[Merged]:
    """Merge each provider's candidates, given in selected provider order, by comparison key."""
    merged: dict[str, Merged] = {}
    for position, (provider, candidates) in enumerate(results):
        for candidate in candidates:
            entry = merged.get(candidate.key)
            if entry is None:
                entry = Merged(
                    candidate.key, dict(candidate.record), candidate.published, (position, candidate.provider_rank)
                )
                merged[candidate.key] = entry
            elif provider in entry.ranks:
                continue  # the same provider returned the URL again; its first rank stands
            else:
                for name, value in candidate.record.items():
                    entry.record.setdefault(name, value)
                if entry.published is None:
                    entry.published = candidate.published
            entry.ranks[provider] = candidate.provider_rank
            engines: Iterable[str | None] = candidate.upstream_engines or (None,)
            entry.attribution.extend(Attribution(provider, candidate.provider_rank, engine) for engine in engines)
    return list(merged.values())


def order(entries: Sequence[Merged], ranking: Ranking) -> list[Merged]:
    def tie(entry: Merged) -> tuple[int, int, str]:
        return (*entry.first, entry.key)

    if ranking == "provider_order":
        return sorted(entries, key=tie)
    relevance = sorted(entries, key=lambda entry: (-entry.score, *tie(entry)))
    if ranking == "relevance":
        return relevance
    position = {id(entry): index for index, entry in enumerate(relevance)}
    return sorted(
        entries,
        key=lambda entry: (
            entry.published is None,
            -(entry.published.toordinal() if entry.published is not None else 0),
            position[id(entry)],
        ),
    )
