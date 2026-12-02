"""One byte budget is shared by every holder of retained bytes."""

from __future__ import annotations

import pytest

from grenslan.service.budget import ByteBudget


def test_reserve_and_release_track_used_bytes() -> None:
    budget = ByteBudget(100)
    assert budget.max_bytes == 100
    assert budget.try_reserve(60)
    assert budget.try_reserve(40)
    assert budget.used == 100
    budget.release(60)
    assert budget.used == 40


def test_reserve_beyond_max_is_refused_and_changes_nothing() -> None:
    budget = ByteBudget(100)
    assert budget.try_reserve(70)
    assert not budget.try_reserve(31)
    assert budget.used == 70


@pytest.mark.parametrize("max_bytes", [0, -1])
def test_budget_needs_at_least_one_byte(max_bytes: int) -> None:
    with pytest.raises(ValueError, match="at least one byte"):
        ByteBudget(max_bytes)
