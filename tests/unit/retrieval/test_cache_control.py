"""Reading the no-store directive of a response's Cache-Control (TC-062 Freshness, PC-067)."""

from __future__ import annotations

import pytest

from grenslan.retrieval.cache_control import is_no_store


@pytest.mark.parametrize("value", ["no-store", "private, No-Store", "max-age=0, no-store", " no-store ,public"])
def test_no_store_is_found_in_any_position_and_case(value: str) -> None:
    assert is_no_store(value) is True


@pytest.mark.parametrize("value", [None, "", "no-cache", "no-storex", "private", 'x="no-store"', "max-age=60"])
def test_other_directives_are_not_no_store(value: str | None) -> None:
    assert is_no_store(value) is False
