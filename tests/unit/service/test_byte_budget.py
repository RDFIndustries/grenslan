"""One byte budget is shared by every holder of retained bytes."""

from __future__ import annotations

from collections.abc import Callable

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


def test_reclaiming_reserve_asks_holders_for_the_shortfall_until_it_fits() -> None:
    budget = ByteBudget(100)
    held = {"first": 30, "second": 40}
    asked: list[tuple[str, int]] = []

    def reclaimer(name: str) -> Callable[[int], None]:
        def give_back(needed: int) -> None:
            asked.append((name, needed))
            freed = min(needed, held[name])
            held[name] -= freed
            budget.release(freed)

        return give_back

    assert budget.try_reserve(70)
    budget.add_reclaimer(reclaimer("first"))
    budget.add_reclaimer(reclaimer("second"))
    assert budget.try_reserve_reclaiming(50)
    assert asked == [("first", 20)]
    assert held == {"first": 10, "second": 40}
    assert budget.used == 100


def test_reclaiming_reserve_fails_unchanged_when_holders_cannot_free_enough() -> None:
    budget = ByteBudget(100)
    assert budget.try_reserve(90)
    freed: list[int] = []

    def give_back(needed: int) -> None:
        freed.append(needed)
        budget.release(5)

    budget.add_reclaimer(give_back)
    assert not budget.try_reserve_reclaiming(20)
    # The holder gave back what it could; nothing was reserved for the refused request.
    assert freed == [10]
    assert budget.used == 85


def test_plain_reserve_never_asks_holders_to_give_back() -> None:
    budget = ByteBudget(10)
    assert budget.try_reserve(10)
    budget.add_reclaimer(lambda needed: pytest.fail("a plain reserve reclaimed bytes"))
    assert not budget.try_reserve(1)
