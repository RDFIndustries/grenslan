"""The in-memory registry of origin holds (TC-062, PC-067)."""

from __future__ import annotations

import anyio
import pytest

from grenslan.config.retrieval_settings import RetrievalSettings
from grenslan.providers import contract as pc
from grenslan.retrieval.holds import ORIGIN_HOLD_MESSAGE, ORIGIN_HOLD_WAITED, OriginHolds, origin_holds


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make(time: FakeTime, *, max_hold_ms: int = 600000, max_entries: int = 4096) -> OriginHolds:
    return OriginHolds(max_hold_ms=max_hold_ms, max_entries=max_entries, clock=time.clock, sleep=time.sleep)


URL = "https://a.test/x"


def admit(
    holds: OriginHolds, time: FakeTime, url: str = URL, *, room_s: float = 100.0, reserve_s: float = 0.25
) -> pc.HoldAdmission:
    return anyio.run(
        lambda: holds.admit(url, deadline_monotonic=time.now + room_s, reserve_s=reserve_s),
    )


def test_constants() -> None:
    assert ORIGIN_HOLD_MESSAGE == "the origin asked for a pause before further requests"
    assert ORIGIN_HOLD_WAITED == "origin_hold_waited"


def test_not_held_is_admitted_without_waiting() -> None:
    time = FakeTime()
    result = admit(make(time), time)
    assert result == pc.HoldAdmission(True)
    assert time.slept == []


def test_held_origin_waits_when_room_remains() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 3000)
    time.now += 1.0
    assert admit(holds, time) == pc.HoldAdmission(True, waited=True)
    assert time.slept == [2.0]
    assert holds.remaining_s(URL) == 0.0


def test_held_origin_without_room_is_refused_with_the_remaining_time() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 5000)
    result = admit(holds, time, room_s=2.0)
    assert result == pc.HoldAdmission(False, retry_after_ms=5000)
    assert time.slept == []


def test_refusal_rounds_the_remaining_time_up() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 5000)
    time.now += 0.0004
    assert admit(holds, time, room_s=1.0).retry_after_ms == 5000


def test_room_equal_to_reserve_waits() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 4000)
    assert admit(holds, time, room_s=4.25, reserve_s=0.25) == pc.HoldAdmission(True, waited=True)
    assert time.slept == [4.0]


def test_room_just_below_reserve_is_refused() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 4000)
    assert admit(holds, time, room_s=4.2, reserve_s=0.25).admitted is False


def test_a_later_hold_extends_and_an_earlier_one_never_shortens() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 2000)
    holds.hold(URL, 5000)
    assert holds.remaining_s(URL) == pytest.approx(5.0)
    holds.hold(URL, 1000)
    assert holds.remaining_s(URL) == pytest.approx(5.0)


def test_a_hold_extended_during_the_wait_is_waited_out_too() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 2000)
    original_sleep = time.sleep

    async def extending_sleep(seconds: float) -> None:
        await original_sleep(seconds)
        if len(time.slept) == 1:
            holds.hold(URL, 3000)

    holds._sleep = extending_sleep
    assert admit(holds, time) == pc.HoldAdmission(True, waited=True)
    assert time.slept == [2.0, 3.0]


def test_a_hold_extended_during_the_wait_is_refused_when_no_room_remains() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 2000)
    original_sleep = time.sleep

    async def extending_sleep(seconds: float) -> None:
        await original_sleep(seconds)
        holds.hold(URL, 30000)

    holds._sleep = extending_sleep
    result = admit(holds, time, room_s=5.0)
    assert result.admitted is False
    assert result.retry_after_ms == 30000


def test_hold_is_capped_by_max_origin_hold_ms() -> None:
    time = FakeTime()
    holds = make(time, max_hold_ms=600000)
    holds.hold(URL, 10**12)
    assert holds.remaining_s(URL) == 600.0


def test_table_is_bounded_and_evicts_the_hold_ending_soonest() -> None:
    time = FakeTime()
    holds = make(time, max_entries=3)
    holds.hold("https://a.test/", 5000)
    holds.hold("https://b.test/", 2000)
    holds.hold("https://c.test/", 9000)
    holds.hold("https://d.test/", 7000)
    assert holds.remaining_s("https://b.test/") == 0.0
    assert holds.remaining_s("https://a.test/") == pytest.approx(5.0)
    assert holds.remaining_s("https://c.test/") == pytest.approx(9.0)
    assert holds.remaining_s("https://d.test/") == pytest.approx(7.0)


def test_extending_an_existing_origin_in_a_full_table_evicts_nothing() -> None:
    time = FakeTime()
    holds = make(time, max_entries=2)
    holds.hold("https://a.test/", 5000)
    holds.hold("https://b.test/", 2000)
    holds.hold("https://b.test/", 8000)
    assert holds.remaining_s("https://a.test/") == pytest.approx(5.0)
    assert holds.remaining_s("https://b.test/") == pytest.approx(8.0)


@pytest.mark.parametrize("settings", [{"max_hold_ms": 0}, {"max_entries": 0}])
def test_zero_settings_turn_holds_off(settings: dict[str, int]) -> None:
    time = FakeTime()
    holds = make(time, **settings)
    holds.hold(URL, 5000)
    assert holds.remaining_s(URL) == 0.0
    assert admit(holds, time) == pc.HoldAdmission(True)


def test_non_positive_retry_after_creates_no_hold() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 0)
    holds.hold(URL, -5)
    assert holds.remaining_s(URL) == 0.0


def test_origins_differ_by_scheme_host_and_port() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 5000)
    assert holds.remaining_s("https://a.test:443/y") > 0
    assert holds.remaining_s("https://A.test/") > 0
    assert holds.remaining_s("http://a.test/") == 0.0
    assert holds.remaining_s("https://a.test:8443/") == 0.0
    assert holds.remaining_s("https://b.test/") == 0.0


@pytest.mark.parametrize("url", ["not a url", "ftp://a.test/", "https://user:pw@a.test/", "https:///x", ""])
def test_an_unparseable_url_is_never_held(url: str) -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(url, 5000)
    assert holds.remaining_s(url) == 0.0
    assert admit(holds, time, url) == pc.HoldAdmission(True)
    assert time.slept == []


def test_expired_holds_are_dropped() -> None:
    time = FakeTime()
    holds = make(time, max_entries=1)
    holds.hold("https://a.test/", 1000)
    time.now += 2.0
    assert holds.remaining_s("https://a.test/") == 0.0
    holds.hold("https://b.test/", 1000)
    assert len(holds._ends) == 1
    time.now += 2.0
    assert admit(holds, time, "https://b.test/") == pc.HoldAdmission(True)
    assert holds._ends == {}


def test_origin_holds_reads_the_settings() -> None:
    holds = origin_holds(RetrievalSettings(max_origin_hold_ms=1000, max_origin_holds=7))
    holds.hold(URL, 5000)
    assert holds.remaining_s(URL) == pytest.approx(1.0, abs=0.05)


def test_hold_admission_accepts_only_consistent_values() -> None:
    with pytest.raises(ValueError, match="admitted request carries no"):
        pc.HoldAdmission(True, retry_after_ms=5)
    with pytest.raises(ValueError, match="refused request carries"):
        pc.HoldAdmission(False)
    with pytest.raises(ValueError, match="refused request carries"):
        pc.HoldAdmission(False, retry_after_ms=0)
    with pytest.raises(ValueError, match="refused request carries"):
        pc.HoldAdmission(False, waited=True, retry_after_ms=5)


def test_a_held_origin_without_a_deadline_is_waited_out() -> None:
    time = FakeTime()
    holds = make(time)
    holds.hold(URL, 3000)
    assert admit(holds, time, room_s=float("inf")) == pc.HoldAdmission(True, waited=True)
    assert time.slept == [3.0]


def test_a_hold_on_an_ipv6_origin_is_logged_with_brackets(caplog: pytest.LogCaptureFixture) -> None:
    holds = make(FakeTime())
    with caplog.at_level("INFO", logger="grenslan.retrieval.holds"):
        holds.hold("https://[2001:db8::1]:8443/a", 2000)
    assert "origin hold on https://[2001:db8::1]:8443 for 2000 ms" in caplog.text
