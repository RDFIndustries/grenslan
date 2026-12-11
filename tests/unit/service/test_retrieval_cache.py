"""The per-owner index of kept web_open answers (TC-062 Freshness)."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.service.retrieval_cache import CacheEntry, CacheKey, RetrievalCache

pytestmark = pytest.mark.gate("R-G18")

OWNER = ("app", "user", "agent", "instance")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def key(url: str = "https://example.org/a", **changes: Any) -> CacheKey:
    fields: dict[str, Any] = {
        "scope": OWNER,
        "url": url,
        "route": "auto",
        "render": None,
        "representation": "original",
        "challenges": "refuse",
        "text_chars": 16_000,
        "may_render": True,
        "challenge_honored": False,
        "http_provider": "direct",
        "browser_provider": "browser",
    }
    fields.update(changes)
    return CacheKey(**fields)


def entry(*artifact_ids: str, stored_at: float = 0.0, no_store: bool = False) -> CacheEntry:
    return CacheEntry(
        item={"requested_url": "https://example.org/a", "status": "completed"},
        artifact_ids=frozenset(artifact_ids or ("art_1",)),
        stored_at=stored_at,
        etag=None,
        last_modified=None,
        no_store=no_store,
        route_used="http",
    )


def everything(_: str) -> bool:
    return True


def made(clock: Clock, *, max_entries: int = 10) -> RetrievalCache:
    return RetrievalCache(max_entries=max_entries, reuse_seconds=600, lifetime_seconds=3600, clock=clock)


def test_lookup_respects_max_age_and_lifetime() -> None:
    clock = Clock()
    cache = made(clock)
    cache.store(key(), entry())
    clock.now = 599
    assert cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything) is not None
    clock.now = 601
    assert cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything) is None
    assert cache.lookup(key(), max_age=None, allow_no_store=False, usable=everything) is not None
    clock.now = 3601
    assert cache.lookup(key(), max_age=None, allow_no_store=False, usable=everything) is None
    assert len(cache) == 0


def test_store_stamps_the_entry_with_the_clock() -> None:
    clock = Clock()
    clock.now = 50
    cache = made(clock)
    cache.store(key(), entry(stored_at=-1))
    found = cache.lookup(key(), max_age=None, allow_no_store=False, usable=everything)
    assert found is not None
    assert found.stored_at == 50


def test_no_store_entry_only_with_allow_no_store() -> None:
    cache = made(Clock())
    cache.store(key(), entry(no_store=True))
    assert cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything) is None
    assert cache.lookup(key(), max_age=None, allow_no_store=True, usable=everything) is not None


def test_unusable_artifact_drops_entry() -> None:
    cache = made(Clock())
    cache.store(key(), entry("art_1", "art_2"))
    assert cache.lookup(key(), max_age=None, allow_no_store=False, usable=lambda a: a != "art_2") is None
    assert len(cache) == 0


def test_artifact_ended_drops_every_entry_referencing_it() -> None:
    cache = made(Clock())
    cache.store(key("https://example.org/a"), entry("art_1"))
    cache.store(key("https://example.org/b"), entry("art_1", "art_2"))
    cache.store(key("https://example.org/c"), entry("art_3"))
    cache.artifact_ended("art_1")
    assert len(cache) == 1
    assert cache.lookup(key("https://example.org/c"), max_age=None, allow_no_store=False, usable=everything)


def test_oldest_entry_evicted_at_max_entries() -> None:
    cache = made(Clock(), max_entries=2)
    for name in "abc":
        cache.store(key(f"https://example.org/{name}"), entry(f"art_{name}"))
    assert len(cache) == 2
    assert cache.lookup(key("https://example.org/a"), max_age=None, allow_no_store=False, usable=everything) is None
    cache.artifact_ended("art_a")
    assert len(cache) == 2


def test_a_touched_entry_is_evicted_after_entries_kept_before_it() -> None:
    cache = made(Clock(), max_entries=2)
    cache.store(key("https://example.org/a"), entry("art_a"))
    cache.store(key("https://example.org/b"), entry("art_b"))
    cache.touch(key("https://example.org/a"))
    cache.store(key("https://example.org/c"), entry("art_c"))
    assert cache.lookup(key("https://example.org/a"), max_age=None, allow_no_store=False, usable=everything)
    assert cache.lookup(key("https://example.org/b"), max_age=None, allow_no_store=False, usable=everything) is None


def test_store_replaces_existing_key_and_its_artifact_index() -> None:
    cache = made(Clock())
    cache.store(key(), entry("art_old"))
    cache.store(key(), entry("art_new"))
    assert len(cache) == 1
    cache.artifact_ended("art_old")
    assert len(cache) == 1
    cache.artifact_ended("art_new")
    assert len(cache) == 0


def test_touch_resets_the_reuse_clock_and_drop_removes() -> None:
    clock = Clock()
    cache = made(clock)
    cache.store(key(), entry())
    clock.now = 700
    cache.touch(key())
    assert cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything) is not None
    cache.drop(key())
    assert len(cache) == 0


def test_keys_differ_by_every_field() -> None:
    cache = made(Clock())
    cache.store(key(), entry())
    for change in (
        {"scope": ("app", "other", "agent", "instance")},
        {"route": "http"},
        {"render": True},
        {"representation": "text"},
        {"challenges": "pass"},
        {"text_chars": 100},
        {"may_render": False},
        {"challenge_honored": True},
        {"http_provider": "other"},
        {"browser_provider": None},
    ):
        assert cache.lookup(key(**change), max_age=None, allow_no_store=False, usable=everything) is None, change


@pytest.mark.parametrize("max_entries", [0, -1])
def test_a_cache_holds_at_least_one_entry(max_entries: int) -> None:
    with pytest.raises(ValueError, match="max_entries"):
        RetrievalCache(max_entries=max_entries, reuse_seconds=600, lifetime_seconds=3600)


def test_a_full_table_drops_the_oldest_entry_of_the_context_holding_the_most() -> None:
    other = ("app", "user-2", "agent", "instance")
    cache = made(Clock(), max_entries=3)
    cache.store(key("https://example.org/mine"), entry("art_mine"))
    for name in "ab":
        cache.store(key(f"https://example.org/{name}", scope=other), entry(f"art_{name}"))
    cache.store(key("https://example.org/c", scope=other), entry("art_c"))

    def kept(url: str, scope: tuple[str | None, ...] = OWNER) -> bool:
        found = cache.lookup(key(url, scope=scope), max_age=None, allow_no_store=False, usable=everything)
        return found is not None

    assert kept("https://example.org/mine")
    assert not kept("https://example.org/a", other)
    assert kept("https://example.org/b", other)
    assert kept("https://example.org/c", other)
    assert len(cache) == 3


def test_contexts_holding_as_many_drop_the_oldest_of_their_entries() -> None:
    other = ("app", "user-2", "agent", "instance")
    cache = made(Clock(), max_entries=2)
    cache.store(key("https://example.org/mine"), entry("art_mine"))
    cache.store(key("https://example.org/theirs", scope=other), entry("art_theirs"))
    cache.store(key("https://example.org/new", scope=other), entry("art_new"))
    assert cache.lookup(key("https://example.org/mine"), max_age=None, allow_no_store=False, usable=everything) is None
    assert len(cache) == 2
