"""Host names in the form browsers send them: UTS #46 nontransitional processing (WHATWG URL host parsing)."""

from __future__ import annotations

import pytest

from grenslan.network.policy import DestinationDenied, normalize_host

pytestmark = pytest.mark.gate("I-G02")


@pytest.mark.parametrize(
    ("host", "ascii_host"),
    [
        pytest.param("straße.de", "xn--strae-oqa.de", id="sharp-s-kept"),
        pytest.param("faß.de", "xn--fa-hia.de", id="sharp-s-short"),
        pytest.param("σοφος.gr", "xn--0xaajbq.gr", id="final-sigma-kept"),
        pytest.param("Bücher.Example.", "xn--bcher-kva.example", id="case-and-trailing-dot"),
        pytest.param("bücher\u3002example", "xn--bcher-kva.example", id="ideographic-full-stop"),
        pytest.param("\uff25\uff38\uff21\uff2d\uff30\uff2c\uff25.com", "example.com", id="fullwidth-ascii"),
        pytest.param("xn--bcher-kva.example", "xn--bcher-kva.example", id="already-ascii"),
        pytest.param("my_host.example", "my_host.example", id="underscore"),
        pytest.param("EXAMPLE.org", "example.org", id="ascii"),
        pytest.param("0:0::1", "::1", id="ipv6"),
    ],
)
def test_a_host_takes_the_form_a_browser_sends(host: str, ascii_host: str) -> None:
    assert normalize_host(host) == ascii_host


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("a\u200db.example", id="zero-width-joiner-out-of-context"),
        pytest.param("\u0661\u0662a.example", id="mixed-direction"),
        pytest.param("x" * 64 + ".example", id="label-too-long"),
        pytest.param("bad..example", id="empty-label"),
        pytest.param("ü" * 5000 + ".example", id="oversized-before-mapping"),
        pytest.param("evil.example\uff0fx.example", id="fullwidth-solidus-maps-to-a-path"),
        pytest.param("evil.example\uff1f.example", id="fullwidth-question-mark"),
        pytest.param("user\uff20evil.example", id="fullwidth-at-sign"),
        pytest.param("evil.example%2fx", id="percent"),
        pytest.param("a b.example", id="space"),
    ],
)
def test_a_host_idna_or_dns_cannot_carry_is_refused(host: str) -> None:
    with pytest.raises(DestinationDenied, match="the host name is invalid"):
        normalize_host(host)
