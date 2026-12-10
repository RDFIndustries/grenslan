"""The browser write guard: requests that would change server data are refused outside an action's allowance."""

from __future__ import annotations

import pytest

from grenslan.browser.write_guard import (
    MAX_REFUSALS,
    SUMMARY_MAX_CHARS,
    Refusal,
    WriteGuard,
    normalize_host,
    same_site,
    summary,
)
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


# Background writes (TC-059): refused like any other, kept apart from the refusals reported as issues.


@pytest.mark.parametrize(
    ("host", "page_host", "same"),
    [
        ("www.bbc.com", "a1.api.bbc.com", True),
        ("example.com", "example.com", True),
        ("A.Example.COM.", "example.com", True),
        # Without a public suffix list two sites under one suffix are taken as one: reported, never hidden.
        ("a.github.io", "b.github.io", True),
        ("www.google-analytics.com", "react.dev", False),
        ("10.0.0.1", "10.0.0.2", False),
        ("10.0.0.1", "10.0.0.1", True),
        ("[::1]", "localhost", False),
        ("localhost", "localhost", True),
        ("evil.example.com", "example.org", False),
        # A single-label host and the names under it are one site, so a write between them is reported.
        ("api.intranet", "intranet", True),
        ("a.b.localhost", "localhost", True),
        ("intranet", "other", False),
        ("apiintranet", "intranet", False),
    ],
)
def test_same_site_table(host: str, page_host: str, same: bool) -> None:
    assert same_site(host, page_host) is same
    assert same_site(page_host, host) is same


def test_normalize_host_lowercases_and_drops_a_trailing_dot() -> None:
    assert normalize_host("A1.API.BBC.COM.") == "a1.api.bbc.com"
    assert normalize_host("") is None
    assert normalize_host(None) is None


def test_a_beacon_to_the_same_host_is_background() -> None:
    guard = WriteGuard()
    assert not guard.decide(
        "POST", "https://en.wikipedia.org/beacon/x", resource_type="ping", page_url="https://en.wikipedia.org/wiki/X"
    )
    assert guard.drain() == ((), 0)
    assert guard.drain_background() == (1, ("https://en.wikipedia.org",))
    assert guard.drain_background() == (0, ())


def test_a_cross_site_fetch_is_background() -> None:
    guard = WriteGuard()
    assert not guard.decide(
        "POST", "https://www.google-analytics.com/g/collect", resource_type="fetch", page_url="https://react.dev/"
    )
    assert guard.drain() == ((), 0)
    assert guard.drain_background() == (1, ("https://www.google-analytics.com",))


def test_a_same_site_xhr_is_foreground() -> None:
    guard = WriteGuard()
    assert not guard.decide(
        "POST", "https://api.example.com/q", resource_type="xhr", page_url="https://www.example.com/"
    )
    assert guard.drain() == ((Refusal("POST", "https://api.example.com"),), 0)
    assert guard.drain_background() == (0, ())


def test_a_listed_host_is_background() -> None:
    guard = WriteGuard(frozenset({"a1.api.bbc.com"}))
    assert not guard.decide(
        "POST", "https://A1.API.BBC.COM./hit", resource_type="xhr", page_url="https://www.bbc.com/news"
    )
    assert guard.drain() == ((), 0)
    assert guard.drain_background()[0] == 1


def test_a_navigation_post_is_never_background() -> None:
    guard = WriteGuard()
    assert not guard.decide(
        "POST", "https://elsewhere.example/submit", resource_type="document", page_url=PAGE, navigation=True
    )
    assert guard.drain() == ((Refusal("POST", "https://elsewhere.example"),), 0)
    assert guard.drain_background() == (0, ())


@pytest.mark.parametrize("page_url", [None, "not a url", ""])
def test_an_unreadable_page_url_makes_a_request_foreground(page_url: str | None) -> None:
    guard = WriteGuard()
    assert not guard.decide("POST", "https://elsewhere.example/c", resource_type="ping", page_url=page_url)
    assert guard.drain() == ((Refusal("POST", "https://elsewhere.example"),), 0)
    assert guard.drain_background() == (0, ())


def test_an_unreadable_request_url_is_foreground() -> None:
    guard = WriteGuard()
    assert not guard.decide("POST", "http://[bad", resource_type="ping", page_url=PAGE)
    assert guard.drain() == ((Refusal("POST", "unknown"),), 0)


@pytest.mark.parametrize("kind", ["WEBSOCKET", "SHAREDWORKER"])
def test_websocket_and_sharedworker_refusals_stay_foreground(kind: str) -> None:
    guard = WriteGuard(frozenset({"elsewhere.example"}))
    guard.refuse(kind, "wss://elsewhere.example/socket")
    assert guard.drain() == ((Refusal(kind, "wss://elsewhere.example"),), 0)
    assert guard.drain_background() == (0, ())


def test_background_count_is_exact_past_the_record_cap() -> None:
    guard = WriteGuard()
    for index in range(MAX_REFUSALS + 6):
        guard.decide("POST", f"https://t{index}.tracker.example/c", resource_type="fetch", page_url=PAGE)
        guard.decide("POST", "https://example.org/api", resource_type="xhr", page_url=PAGE)
    count, origins = guard.drain_background()
    assert count == MAX_REFUSALS + 6
    assert len(origins) == 16
    refusals, dropped = guard.drain()
    assert (len(refusals), dropped) == (MAX_REFUSALS, 6)


def test_foreground_refused_counts_only_foreground() -> None:
    guard = WriteGuard()
    guard.decide("POST", "https://tracker.example/c", resource_type="fetch", page_url=PAGE)
    guard.decide("POST", "https://example.org/api", resource_type="xhr", page_url=PAGE)
    assert (guard.refused, guard.foreground_refused) == (2, 1)


def test_summary_names_only_foreground_refusals() -> None:
    guard = WriteGuard()
    guard.decide("POST", "https://tracker.example/c", resource_type="fetch", page_url=PAGE)
    guard.decide("POST", "https://example.org/api", resource_type="xhr", page_url=PAGE)
    message = summary(*guard.drain())
    assert "tracker.example" not in message
    assert "POST https://example.org" in message


SUBMIT = Allowed("submit", method="POST", action_url="https://example.org/subscribe")
LOGIN = Allowed(
    "authenticate", method="POST", action_url="https://example.org/login", login_origin="https://example.org"
)


@pytest.mark.parametrize("allowed", [SUBMIT, LOGIN], ids=["submit", "authenticate"])
def test_a_cross_site_write_during_a_submit_or_login_is_reported(allowed: Allowed) -> None:
    # The write may be the action's own effect (a form whose script posts to another site), so it is never quieted.
    guard = WriteGuard(frozenset({"listed.example.org"}))
    with guard.allow(allowed):
        assert not guard.decide("POST", "https://api.mailer.example/subscribe", resource_type="fetch", page_url=PAGE)
        assert not guard.decide("POST", "https://listed.example.org/c", resource_type="xhr", page_url=PAGE)
        assert not guard.decide("POST", "https://tracker.example/b", resource_type="ping", page_url=PAGE)
    refusals, _ = guard.drain()
    assert refusals == (
        Refusal("POST", "https://api.mailer.example"),
        Refusal("POST", "https://listed.example.org"),
    )
    assert guard.drain_background()[0] == 1


def test_a_cross_site_write_during_a_read_action_stays_background() -> None:
    guard = WriteGuard()
    with guard.allow(Allowed("read")):
        assert not guard.decide("POST", "https://tracker.example/c", resource_type="fetch", page_url=PAGE)
    assert guard.drain() == ((), 0)
    assert guard.drain_background()[0] == 1


def test_a_cross_site_write_after_a_submit_s_page_moved_on_stays_background() -> None:
    guard = WriteGuard()
    with guard.allow(SUBMIT):
        guard.end_allowance()
        assert not guard.decide("POST", "https://tracker.example/c", resource_type="fetch", page_url=PAGE)
    assert guard.drain() == ((), 0)
    assert guard.drain_background()[0] == 1
