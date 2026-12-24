"""Stripping captured challenge pages into fixtures (``scripts/challenge_fixtures.py``)."""

from __future__ import annotations

from pathlib import Path

import challenge_fixtures
import pytest
from challenge_fixtures import READ_LIMIT, FixtureRefused, Sidecar, leaks, make_fixture, strip_page, write_fixture

from grenslan.retrieval.challenges import detect_challenge

FIELDS: dict[str, object] = {
    "vendor": "datadome",
    "site": "shop.example",
    "path": "/",
    "route": "http",
    "captured_on": "2026-12-09",
    "http_status": 403,
    "content_type": "text/html",
    "signal_headers": (),
    "headers_captured": False,
    "user_agent": "grenslan",
    "kind": "challenge",
}


def test_strip_keeps_only_detector_structure() -> None:
    raw = (
        b'<html><head><meta name="description" content="secret words"><style>.a{}</style></head>'
        b'<body data-session="s3cr3t"><p>Visible prose</p><script>var dd={"cid":"abc"}</script>'
        b'<script src="https://ct.captcha-delivery.com/c.js?x=1#f"></script></body></html>'
    )
    stripped = strip_page(raw)
    assert b'src="https://ct.captcha-delivery.com/c.js"' in stripped
    for gone in (b"Visible", b"var dd", b"meta", b"data-", b"?", b"secret", b"style"):
        assert gone not in stripped


def test_strip_keeps_ids_and_classes() -> None:
    assert b'<div id="px-captcha" class="a b"></div>' in strip_page(
        b'<div id="px-captcha" class="a b" title="t">x</div>'
    )


def test_strip_drops_src_on_other_tags() -> None:
    assert b"src" not in strip_page(b'<img src="https://tracker.example/p.gif?u=1">')


def test_a_marker_past_the_read_limit_stays_out() -> None:
    raw = b"<p>" + b"x" * 2000 + b'<div id="px-captcha"></div>'
    assert detect_challenge({}, strip_page(raw, limit=1000), limit=READ_LIMIT) == ()


def test_leak_check_rejects_a_token_in_a_kept_class() -> None:
    raw = b'<div class="cf-chl-' + b"0123456789abcdef" * 2 + b'"></div>'
    assert leaks(strip_page(raw))
    with pytest.raises(FixtureRefused):
        make_fixture(raw, FIELDS, headers={})


def test_leak_check_rejects_a_long_path_segment() -> None:
    assert leaks(b'<script src="https://cdn.example/' + b"A" * 30 + b'/c.js"></script>')


def test_leak_check_rejects_denylisted_names() -> None:
    for word in (b"cid", b"Cookie", b"hsh", b"_pxUuid"):
        assert leaks(b'<div id="x-' + word + b'"></div>')


def test_leak_check_allows_short_vendor_paths() -> None:
    assert leaks(strip_page(b'<script src="/HYx10rg3/captcha/captcha.js?a=c&u=1"></script>')) == []


def test_make_fixture_records_markers_and_version() -> None:
    raw = b'<html><body><p>Blocked</p><script src="https://ct.captcha-delivery.com/c.js"></script></body></html>'
    body, sidecar = make_fixture(raw, FIELDS, headers={})
    assert sidecar.expected_markers == ("datadome.captcha",)
    assert sidecar.markers_version_at_capture == "2"
    assert detect_challenge({}, body, limit=READ_LIMIT) == ("datadome.captcha",)


def test_make_fixture_reads_headers_whatever_the_body() -> None:
    fields = {**FIELDS, "signal_headers": (("x-px-blocked", "1"),), "headers_captured": True}
    _, sidecar = make_fixture(b"<p>held</p>", fields, headers={"x-px-blocked": "1"})
    assert sidecar.expected_markers == ("perimeterx.header",)


def test_make_fixture_refuses_when_stripping_changes_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(challenge_fixtures, "strip_page", lambda raw, limit=READ_LIMIT: b"<html></html>")
    with pytest.raises(FixtureRefused, match="markers"):
        make_fixture(b'<div id="px-captcha"></div>', FIELDS, headers={})


def test_sidecar_round_trips(tmp_path: Path) -> None:
    body, sidecar = make_fixture(b'<div id="px-captcha"></div>', FIELDS, headers={})
    write_fixture(tmp_path, "sample", body, sidecar)
    assert (tmp_path / "sample.html").read_bytes() == body
    assert Sidecar.from_json((tmp_path / "sample.json").read_text()) == sidecar


def test_elements_after_a_kept_script_still_count() -> None:
    raw = b'<script src="/x/captcha.js"></script><style class="s">p{}</style><div id="px-captcha"></div>'
    assert detect_challenge({}, strip_page(raw), limit=READ_LIMIT) == ("perimeterx.captcha",)


@pytest.mark.parametrize(
    "stripped",
    [
        b'<div class="cf-chl-8f1a2b3c4d5e6f70"></div>',
        b'<div id="550e8400-e29b-41d4-a716-446655440000"></div>',
        b'<script src="https://site.example/cdn-cgi/challenge-platform/jsd/8f1a2b3c4d5e6f70-LHR/main.js"></script>',
        b'<div id="tok-AbCdEfGhIjKlMnOp-QrStUvWxYz012345"></div>',
        b'<div id="session-123456789012"></div>',
    ],
    ids=["ray-id-class", "uuid-id", "ray-id-path", "hyphenated-token", "long-number"],
)
def test_leak_check_rejects_short_and_hyphenated_identifiers(stripped: bytes) -> None:
    assert leaks(stripped)


def test_leak_check_allows_vendor_words_and_short_ids() -> None:
    page = (
        b'<div class="px-captcha-error-message"></div><input id="input-1"></input>'
        b'<script src="https://client.px-cloud.net/PXHYx10rg3/main.min.js"></script>'
    )
    assert leaks(page) == []


@pytest.mark.parametrize(
    "stripped",
    [
        b'<x-a8f9e2b7c1d34f id="ok"></x-a8f9e2b7c1d34f>',
        b'<tok-AbCdEfGhIjKlMnOpQrStUvWxYz class="a"></tok-AbCdEfGhIjKlMnOpQrStUvWxYz>',
    ],
    ids=["identifier-tag", "token-tag"],
)
def test_leak_check_reads_tag_names(stripped: bytes) -> None:
    assert leaks(stripped)


def test_the_read_limit_is_the_service_default() -> None:
    from grenslan.config.retrieval_settings import RetrievalSettings

    assert RetrievalSettings().auto_render_inspect_bytes == READ_LIMIT
