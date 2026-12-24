"""Structural recognition of bot-detection challenge pages."""

from __future__ import annotations

import pytest

from grenslan.retrieval.challenges import (
    CHALLENGE_MARKERS_VERSION,
    CHALLENGE_SIGNAL_HEADERS,
    body_may_hold_markers,
    detect_challenge,
    signal_header_values,
)

LIMIT = 65536


def _detect(html: str, headers: dict[str, str] | None = None, *, limit: int = LIMIT) -> tuple[str, ...]:
    return detect_challenge(headers or {}, html.encode(), limit=limit)


def test_detects_header_marker() -> None:
    assert detect_challenge({"CF-Mitigated": "challenge"}, None, limit=LIMIT) == ("cloudflare.header",)
    assert detect_challenge({"cf-mitigated": "block"}, None, limit=LIMIT) == ()


def test_detects_turnstile_script() -> None:
    html = (
        '<body class="cf-challenge-running">'
        '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>'
        '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'
        '<div class="cf-turnstile"></div></body>'
    )
    assert _detect(html) == ("cloudflare.interstitial",)


def test_platform_script_alone_is_not_a_challenge() -> None:
    html = '<body><p>Hello</p><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></body>'
    assert _detect(html) == ()


def test_challenge_form_needs_the_platform_script() -> None:
    form = '<form id="challenge-form"></form>'
    assert _detect(f"<body>{form}</body>") == ()
    assert _detect(f'<body>{form}<script src="/cdn-cgi/challenge-platform/x"></script></body>') == (
        "cloudflare.interstitial",
    )


def test_article_mentioning_recaptcha_is_not_a_challenge() -> None:
    html = (
        "<body><p>Sites use reCAPTCHA, hCaptcha, Turnstile, px-captcha and cf-challenge-running"
        " to stop bots.</p></body>"
    )
    assert _detect(html) == ()


def test_contact_page_with_recaptcha_widget_is_not_a_challenge() -> None:
    html = (
        "<body><h1>Contact us</h1><form><input name=email></form>"
        '<script src="https://www.google.com/recaptcha/api.js"></script><div class="g-recaptcha"></div></body>'
    )
    assert _detect(html) == ()


def test_sitewide_vendor_scripts_are_not_markers() -> None:
    html = (
        "<body><p>Welcome</p>"
        '<script src="https://js.hcaptcha.com/1/api.js"></script>'
        '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'
        '<script src="https://client.px-cloud.net/PX123/main.min.js"></script>'
        '<script src="https://js.datadome.co/tags.js"></script>'
        '<script src="/akam/13/pixel_abc"></script><script src="/_Incapsula_Resource?SWJIYLWA=1"></script></body>'
    )
    assert _detect(html) == ()


def test_vendor_interstitials() -> None:
    assert _detect('<div id="px-captcha"></div>') == ("perimeterx.captcha",)
    assert _detect('<iframe src="https://geo.captcha-delivery.com/captcha/?x=1"></iframe>') == ("datadome.captcha",)
    assert _detect('<iframe src="/_Incapsula_Resource?SWUDNSAI=1"></iframe>') == ("imperva.resource",)
    assert _detect('<div id="sec-if-cpt-container"></div>') == ("akamai.interstitial",)
    assert _detect('<script src="/_sec/cp_challenge/ak-challenge-3-0.htm"></script>') == ("akamai.interstitial",)


def test_marker_names_are_stable_and_sorted() -> None:
    html = (
        '<div id="px-captcha"></div><div class="cf-chl-widget"></div><iframe src="//x.captcha-delivery.com/c"></iframe>'
    )
    assert _detect(html, {"cf-mitigated": "challenge"}) == (
        "cloudflare.header",
        "cloudflare.interstitial",
        "datadome.captcha",
        "perimeterx.captcha",
    )
    assert CHALLENGE_MARKERS_VERSION


def test_markers_beyond_the_limit_are_not_seen() -> None:
    html = "<body>" + " " * 100 + '<div id="px-captcha"></div>'
    assert _detect(html, limit=50) == ()


def test_invalid_utf8_and_cut_mid_tag_do_not_raise() -> None:
    body = b'<div id="px-captcha"></div>\xff\xfe<div id="'
    assert detect_challenge({}, body, limit=len(body) - 2) == ("perimeterx.captcha",)


def test_bogus_charset_and_empty_body() -> None:
    assert _detect('<meta charset="nope"><div id="px-captcha"></div>') == ("perimeterx.captcha",)
    assert detect_challenge({}, b"", limit=10) == ()


@pytest.mark.parametrize(
    ("content_type", "markup"),
    [
        ("text/html", True),
        ("Text/HTML; charset=utf-8", True),
        ("application/xhtml+xml", True),
        (None, True),
        ("", True),
        ("not a media type", True),
        ("unknown/unknown", True),
        ("Application/Unknown", True),
        ("text/plain", False),
        ("text/markdown; charset=utf-8", False),
        ("application/javascript", False),
        ("application/json", False),
    ],
)
def test_only_a_markup_or_untyped_body_is_read_for_markers(content_type: str | None, markup: bool) -> None:
    assert body_may_hold_markers(content_type) is markup


def test_signal_headers_name_every_header_the_detector_reads() -> None:
    marking = {"cf-mitigated": "challenge", "x-px-blocked": "1"}
    assert set(marking) == CHALLENGE_SIGNAL_HEADERS
    for name, value in marking.items():
        assert detect_challenge({name: value}, None, limit=0)


def test_signal_header_values_prefers_the_marked_value() -> None:
    assert signal_header_values([("cf-mitigated", "other"), ("CF-Mitigated", "challenge")]) == (
        ("cf-mitigated", "challenge"),
    )
    assert signal_header_values([("cf-mitigated", "a"), ("cf-mitigated", "b")]) == (("cf-mitigated", "a"),)


def test_signal_header_values_drops_unreportable_values_and_other_names() -> None:
    assert signal_header_values([("cf-mitigated", "x" * 1025)]) == ()
    assert signal_header_values([("cf-mitigated", "a\tb")]) == ()
    assert signal_header_values([("cf-mitigated", "x" * 1024)]) == (("cf-mitigated", "x" * 1024),)
    assert signal_header_values([("server", "cloudflare"), ("content-type", "text/html")]) == ()
    assert signal_header_values([]) == ()


def test_detects_perimeterx_block_header() -> None:
    assert detect_challenge({"X-PX-Blocked": "1"}, None, limit=LIMIT) == ("perimeterx.header",)
    assert detect_challenge({"x-px-blocked": " 1 "}, None, limit=LIMIT) == ("perimeterx.header",)
    for value in ("0", "", "true", "11"):
        assert detect_challenge({"x-px-blocked": value}, None, limit=LIMIT) == ()


def test_perimeterx_header_is_a_signal_header() -> None:
    assert "x-px-blocked" in CHALLENGE_SIGNAL_HEADERS
    assert signal_header_values([("X-PX-Blocked", "0"), ("x-px-blocked", "1")]) == (("x-px-blocked", "1"),)


def test_markers_version_names_the_perimeterx_header_list() -> None:
    assert CHALLENGE_MARKERS_VERSION == "2"
