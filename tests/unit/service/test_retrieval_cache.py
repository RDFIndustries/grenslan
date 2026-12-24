"""The index of kept web_open answers, by sharing scope (TC-062 Freshness)."""

from __future__ import annotations

from typing import Any

import anyio
import pytest

from grenslan.search.cursors import Owner
from grenslan.service.retrieval_cache import CacheEntry, CacheKey, Flight, RetrievalCache, sharing_scope

pytestmark = [pytest.mark.gate("R-G18"), pytest.mark.gate("A-G03")]

OWNER: Owner = ("app", "user", "agent", "instance")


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
        "http_providers": ("direct",),
        "browser_providers": ("browser",),
    }
    fields.update(changes)
    return CacheKey(**fields)


def entry(
    *blobs: str,
    stored_at: float = 0.0,
    no_store: bool = False,
    maker: Owner = OWNER,
    shareable: bool = False,
) -> CacheEntry:
    return CacheEntry(
        item={"requested_url": "https://example.org/a", "status": "completed"},
        blobs=blobs or ("blob_1",),
        stored_at=stored_at,
        etag=None,
        last_modified=None,
        no_store=no_store,
        route_used="http",
        maker=maker,
        shareable=shareable,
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


def test_unusable_bytes_drop_the_entry() -> None:
    cache = made(Clock())
    cache.store(key(), entry("blob_1", "blob_2"))
    assert cache.lookup(key(), max_age=None, allow_no_store=False, usable=lambda handle: handle != "blob_2") is None
    assert len(cache) == 0


def test_blob_ended_drops_every_entry_referencing_it() -> None:
    cache = made(Clock())
    cache.store(key("https://example.org/a"), entry("blob_1"))
    cache.store(key("https://example.org/b"), entry("blob_1", "blob_2"))
    cache.store(key("https://example.org/c"), entry("blob_3"))
    cache.blob_ended("blob_1")
    assert len(cache) == 1
    assert cache.lookup(key("https://example.org/c"), max_age=None, allow_no_store=False, usable=everything)


def test_oldest_entry_evicted_at_max_entries() -> None:
    cache = made(Clock(), max_entries=2)
    for name in "abc":
        cache.store(key(f"https://example.org/{name}"), entry(f"blob_{name}"))
    assert len(cache) == 2
    assert cache.lookup(key("https://example.org/a"), max_age=None, allow_no_store=False, usable=everything) is None
    cache.blob_ended("blob_a")
    assert len(cache) == 2


def test_a_touched_entry_is_evicted_after_entries_kept_before_it() -> None:
    cache = made(Clock(), max_entries=2)
    cache.store(key("https://example.org/a"), entry("blob_a"))
    cache.store(key("https://example.org/b"), entry("blob_b"))
    renewed(cache, key("https://example.org/a"))
    cache.store(key("https://example.org/c"), entry("blob_c"))
    assert cache.lookup(key("https://example.org/a"), max_age=None, allow_no_store=False, usable=everything)
    assert cache.lookup(key("https://example.org/b"), max_age=None, allow_no_store=False, usable=everything) is None


def test_store_replaces_existing_key_and_its_blob_index() -> None:
    cache = made(Clock())
    cache.store(key(), entry("blob_old"))
    cache.store(key(), entry("blob_new"))
    assert len(cache) == 1
    cache.blob_ended("blob_old")
    assert len(cache) == 1
    cache.blob_ended("blob_new")
    assert len(cache) == 0


def renewed(cache: RetrievalCache, at: CacheKey, *, no_store: bool = False, private: bool = False) -> None:
    """Count the entry kept for ``at`` as revalidated by a 304 with these facts."""
    found = cache.lookup(at, max_age=None, allow_no_store=True, usable=everything)
    assert found is not None
    cache.revalidated(at, found, no_store=no_store, private=private)


def test_revalidated_resets_the_reuse_clock_and_drop_removes() -> None:
    clock = Clock()
    cache = made(clock)
    cache.store(key(), entry())
    clock.now = 700
    renewed(cache, key())
    assert cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything) is not None
    cache.drop(key())
    assert len(cache) == 0


def test_revalidated_and_drop_leave_an_entry_kept_after_the_one_checked() -> None:
    clock = Clock()
    cache = made(clock)
    cache.store(key(), entry("blob_old"))
    checked = cache.lookup(key(), max_age=None, allow_no_store=True, usable=everything)
    assert checked is not None
    clock.now = 100
    cache.store(key(), entry("blob_new"))
    clock.now = 700
    cache.revalidated(key(), checked, no_store=True, private=True)
    cache.drop(key(), checked)
    newer = cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything)
    assert newer is not None
    assert (newer.blobs, newer.stored_at, newer.shareable) == (("blob_new",), 100, False)
    clock.now = 701
    assert cache.lookup(key(), max_age=600, allow_no_store=False, usable=everything) is None
    cache.drop(key(), newer)
    assert len(cache) == 0


@pytest.mark.parametrize(
    ("no_store", "private", "shareable"),
    [(False, False, True), (False, True, False), (True, False, False)],
)
def test_a_304_never_makes_an_entry_shareable_and_may_stop_it(no_store: bool, private: bool, shareable: bool) -> None:
    for was in (True, False):
        cache = made(Clock())
        cache.store(key(), entry(shareable=was))
        renewed(cache, key(), no_store=no_store, private=private)
        found = cache.lookup(key(), max_age=None, allow_no_store=True, usable=everything)
        assert found is not None
        assert found.shareable is (was and shareable)
        assert found.no_store is no_store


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
        {"http_providers": ("other",)},
        {"browser_providers": ()},
    ):
        assert cache.lookup(key(**change), max_age=None, allow_no_store=False, usable=everything) is None, change


@pytest.mark.parametrize("max_entries", [0, -1])
def test_a_cache_holds_at_least_one_entry(max_entries: int) -> None:
    with pytest.raises(ValueError, match="max_entries"):
        RetrievalCache(max_entries=max_entries, reuse_seconds=600, lifetime_seconds=3600)


def test_a_full_table_drops_the_oldest_entry_of_the_context_holding_the_most() -> None:
    other: Owner = ("app", "user-2", "agent", "instance")
    cache = made(Clock(), max_entries=3)
    cache.store(key("https://example.org/mine"), entry("blob_mine"))
    for name in "ab":
        cache.store(key(f"https://example.org/{name}", scope=other), entry(f"blob_{name}", maker=other))
    cache.store(key("https://example.org/c", scope=other), entry("blob_c", maker=other))

    def kept(url: str, scope: tuple[str | None, ...] = OWNER) -> bool:
        found = cache.lookup(key(url, scope=scope), max_age=None, allow_no_store=False, usable=everything)
        return found is not None

    assert kept("https://example.org/mine")
    assert not kept("https://example.org/a", other)
    assert kept("https://example.org/b", other)
    assert kept("https://example.org/c", other)
    assert len(cache) == 3


def test_contexts_holding_as_many_drop_the_oldest_of_their_entries() -> None:
    other: Owner = ("app", "user-2", "agent", "instance")
    cache = made(Clock(), max_entries=2)
    cache.store(key("https://example.org/mine"), entry("blob_mine"))
    cache.store(key("https://example.org/theirs", scope=other), entry("blob_theirs", maker=other))
    cache.store(key("https://example.org/new", scope=other), entry("blob_new", maker=other))
    assert cache.lookup(key("https://example.org/mine"), max_age=None, allow_no_store=False, usable=everything) is None
    assert len(cache) == 2


def test_sharing_scope_per_mode() -> None:
    same_app = ("app", "user-2", "agent-2", "instance-2")
    other_app = ("app-2", "user", "agent", "instance")
    assert sharing_scope("owner", OWNER) == OWNER
    assert sharing_scope("owner", same_app) != sharing_scope("owner", OWNER)
    assert sharing_scope("application", OWNER) == sharing_scope("application", same_app) == ("application", "app")
    assert sharing_scope("application", other_app) == ("application", "app-2")
    assert sharing_scope("all_applications", OWNER) == sharing_scope("all_applications", other_app) == ("all",)


def test_fairness_counts_entries_by_the_context_that_made_them() -> None:
    shared = ("application", "app")
    other: Owner = ("app", "user-2", "agent", "instance")
    cache = made(Clock(), max_entries=3)
    cache.store(key("https://example.org/theirs", scope=shared), entry("blob_t", maker=other))
    for name in "ab":
        cache.store(key(f"https://example.org/{name}", scope=shared), entry(f"blob_{name}"))
    cache.store(key("https://example.org/c", scope=shared), entry("blob_c"))

    def kept(url: str) -> bool:
        found = cache.lookup(key(url, scope=shared), max_age=None, allow_no_store=False, usable=everything)
        return found is not None

    assert kept("https://example.org/theirs")
    assert not kept("https://example.org/a")
    assert kept("https://example.org/b")
    assert kept("https://example.org/c")


async def test_a_flight_gives_an_entry_that_may_not_be_shared_only_to_its_maker() -> None:
    other: Owner = ("app", "user-2", "agent", "instance")
    flight = Flight("call-1")
    private = entry(maker=OWNER, shareable=False)
    answers: dict[str, CacheEntry | None] = {}

    async def wait(name: str, owner: Owner) -> None:
        answers[name] = await flight.wait("call-2", owner)

    async with anyio.create_task_group() as group:
        group.start_soon(wait, "maker", OWNER)
        group.start_soon(wait, "other", other)
        await anyio.sleep(0)
        RetrievalCache(max_entries=1, reuse_seconds=1, lifetime_seconds=1).finish(key(), flight, private)
    assert answers == {"maker": private, "other": None}


async def test_a_flight_gives_a_shareable_entry_to_every_owner() -> None:
    other: Owner = ("app", "user-2", "agent", "instance")
    flight = Flight("call-1")
    shared = entry(maker=OWNER, shareable=True)
    cache = RetrievalCache(max_entries=1, reuse_seconds=1, lifetime_seconds=1)
    cache.finish(key(), flight, shared)
    assert await flight.wait("call-2", other) is shared
