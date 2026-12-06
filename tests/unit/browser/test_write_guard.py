"""The browser write guard: requests that would change server data are refused outside an action's allowance."""

from __future__ import annotations

import pytest

from grenslan.browser.write_guard import MAX_REFUSALS, SUMMARY_MAX_CHARS, Refusal, WriteGuard, summary
from grenslan.providers.effects import Allowed

pytestmark = pytest.mark.gate("R-G08")

PAGE = "https://example.org/page"


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "get"])
def test_get_head_options_are_allowed(method: str) -> None:
    guard = WriteGuard()
    assert guard.decide(method, PAGE)
    assert guard.drain() == ((), 0)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "PROPFIND", "post"])
def test_data_changing_methods_are_refused_by_default(method: str) -> None:
    guard = WriteGuard()
    assert not guard.decide(method, "https://example.org/api/buy?item=7")
    assert guard.drain() == ((Refusal(method.upper(), "https://example.org"),), 0)


def test_a_refusal_records_the_origin_not_the_full_url() -> None:
    guard = WriteGuard()
    guard.decide("POST", "https://shop.example:8443/cart/checkout?card=4111#x")
    (refusal,), _ = guard.drain()
    assert refusal == Refusal("POST", "https://shop.example:8443")


def test_an_unparseable_url_is_refused_with_an_unknown_origin() -> None:
    guard = WriteGuard()
    assert not guard.decide("POST", "https://[bad")
    assert guard.drain() == ((Refusal("POST", "unknown"),), 0)


def test_a_submit_allowance_admits_exactly_one_matching_request() -> None:
    guard = WriteGuard()
    allowed = Allowed("submit", method="POST", action_url="https://example.org/search")
    with guard.allow(allowed):
        assert guard.decide("POST", "https://example.org/search")
        assert not guard.decide("POST", "https://example.org/search")
    assert len(guard.drain()[0]) == 1


def test_a_submit_allowance_ignores_the_fragment() -> None:
    guard = WriteGuard()
    with guard.allow(Allowed("submit", method="POST", action_url="https://example.org/search#top")):
        assert guard.decide("POST", "https://example.org/search")


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("PUT", "https://example.org/search"),
        ("POST", "https://example.org/other"),
        ("POST", "https://evil.test/search"),
    ],
)
def test_a_submit_allowance_refuses_a_different_url_or_method(method: str, url: str) -> None:
    guard = WriteGuard()
    with guard.allow(Allowed("submit", method="POST", action_url="https://example.org/search")):
        assert not guard.decide(method, url)


def test_an_authenticate_allowance_admits_only_its_form_s_request_once() -> None:
    guard = WriteGuard()
    allowed = Allowed(
        "authenticate", method="POST", action_url="https://example.org/session", login_origin="https://example.org"
    )
    with guard.allow(allowed):
        assert not guard.decide("POST", "https://example.org/api/delete-account")
        assert not guard.decide("PUT", "https://example.org/session")
        assert guard.decide("POST", "https://example.org/session#top")
        assert not guard.decide("POST", "https://example.org/session")
        assert guard.decide("GET", "https://example.org/home")


def test_an_authenticate_allowance_off_the_login_origin_admits_nothing() -> None:
    guard = WriteGuard()
    allowed = Allowed(
        "authenticate", method="POST", action_url="https://idp.example/session", login_origin="https://example.org"
    )
    with guard.allow(allowed):
        assert not guard.decide("POST", "https://idp.example/session")


@pytest.mark.parametrize("effect", ["read", "navigate", "other"])
def test_other_classes_open_no_allowance(effect: str) -> None:
    guard = WriteGuard()
    with guard.allow(Allowed(effect, action_url="https://example.org/x")):  # type: ignore[arg-type]
        assert not guard.decide("POST", "https://example.org/x")


def test_an_allowance_ends_with_its_action() -> None:
    guard = WriteGuard()
    with guard.allow(Allowed("authenticate", login_origin="https://example.org")):
        pass
    assert not guard.decide("POST", "https://example.org/session")


def test_an_allowance_ends_when_its_action_fails() -> None:
    guard = WriteGuard()
    with pytest.raises(RuntimeError), guard.allow(Allowed("authenticate", login_origin="https://example.org")):
        raise RuntimeError
    assert not guard.decide("POST", "https://example.org/session")


def test_allowances_do_not_nest() -> None:
    guard = WriteGuard()
    with guard.allow(Allowed("read")), pytest.raises(RuntimeError), guard.allow(Allowed("read")):
        pass


def test_refusals_are_bounded_and_counted() -> None:
    guard = WriteGuard()
    for index in range(MAX_REFUSALS + 10):
        guard.decide("POST", f"https://site{index}.example/x")
    refusals, dropped = guard.drain()
    assert len(refusals) == MAX_REFUSALS
    assert dropped == 10
    assert guard.drain() == ((), 0)
    assert MAX_REFUSALS == 64


def test_a_huge_url_is_bounded_before_parsing() -> None:
    guard = WriteGuard()
    guard.decide("POST", "https://example.org/" + "a" * 10_000_000)
    assert guard.drain() == ((Refusal("POST", "https://example.org"),), 0)


def test_an_oversize_method_is_cut() -> None:
    guard = WriteGuard()
    guard.decide("X" * 1000, PAGE)
    (refusal,), _ = guard.drain()
    assert len(refusal.method) <= 16


def test_the_summary_names_methods_and_origins_and_is_bounded() -> None:
    text = summary((Refusal("POST", "https://a.example"), Refusal("PUT", "https://b.example")), 3)
    assert text == (
        "the browser refused 5 request(s) that would change data on a server: "
        "POST https://a.example, PUT https://b.example, and 3 more"
    )
    many = tuple(Refusal("POST", "https://" + "x" * 200 + f"{i}.example") for i in range(64))
    assert len(summary(many, 0)) <= SUMMARY_MAX_CHARS


def test_the_refusal_count_runs_on_across_drains() -> None:
    guard = WriteGuard()
    for index in range(MAX_REFUSALS + 3):
        guard.decide("POST", f"https://site{index}.example/x")
    guard.refuse("WEBSOCKET", "wss://chat.example/")
    guard.drain()
    guard.decide("PUT", PAGE)
    assert guard.refused == MAX_REFUSALS + 5


def test_an_allowance_can_end_before_its_action_does() -> None:
    """Once the action's page has committed, the page that loads gets no allowance of the action."""
    guard = WriteGuard()
    allowed = Allowed(
        "authenticate", method="POST", action_url="https://example.org/session", login_origin="https://example.org"
    )
    with guard.allow(allowed):
        guard.end_allowance()
        assert not guard.decide("POST", "https://example.org/session")
        assert guard.decide("GET", "https://example.org/home")
    guard.end_allowance()
    with guard.allow(allowed):
        assert guard.decide("POST", "https://example.org/session")
