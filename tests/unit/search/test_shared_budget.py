"""Concurrent providers of one search share a single download budget (T-444, PC-057)."""

from __future__ import annotations

import pytest

from grenslan.service.execution import LEDGER, BudgetExhausted

from fixture_providers import FixtureBehaviour
from search_fixtures import d, searcher

pytestmark = pytest.mark.gate("F-G11")


def behaviour(index: int) -> FixtureBehaviour:
    return FixtureBehaviour(results=(d(1, f"https://example.org/{index}"),), download_charge=400)


async def test_parallel_providers_share_one_download_budget() -> None:
    search = await searcher({name: behaviour(i) for i, name in enumerate(("one", "two", "three"))})
    envelope = await search(execution={"max_download_bytes": 1000})
    contexts = [search.calls[name].contexts[0] for name in ("one", "two", "three")]
    handles = {context.budget_handle for context in contexts}
    assert len(handles) == 1
    charged = sum(search.calls[name].charged for name in ("one", "two", "three"))
    assert charged <= 1000
    limited = [issue for issue in envelope["issues"] if issue["code"] == "resource_limit"]
    assert len(limited) == 1
    assert envelope["status"] == "partial"


async def test_budget_is_closed_after_the_search() -> None:
    search = await searcher({"one": behaviour(0)})
    await search(execution={"max_download_bytes": 1000})
    handle = search.calls["one"].contexts[0].budget_handle
    try:
        LEDGER.charge(handle, 1)
    except BudgetExhausted:
        return
    raise AssertionError("the budget stayed open after the search ended")


async def test_operator_download_limit_applies_without_a_request_limit() -> None:
    search = await searcher(
        {name: behaviour(i) for i, name in enumerate(("one", "two", "three"))}, max_download_bytes=500
    )
    await search()
    charged = sum(search.calls[name].charged for name in ("one", "two", "three"))
    assert charged <= 500
