"""Generated SearXNG settings (SEARXNG-EGRESS.md S3)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from grenslan.searxng.settings import render_settings

pytestmark = pytest.mark.gate("F-G06")


def rendered(**overrides: Any) -> dict[str, Any]:
    options: dict[str, Any] = {
        "engines": ["duckduckgo", "google cse"],
        "secret_key": "fixture-secret-not-a-credential",
        "relay_port": 3128,
        "request_timeout": 3.0,
        "max_request_timeout": 6.0,
    }
    options.update(overrides)
    return json.loads(render_settings(**options))  # type: ignore[no-any-return]


def test_only_the_configured_engines_are_kept() -> None:
    assert rendered()["use_default_settings"] == {"engines": {"keep_only": ["duckduckgo", "google cse"]}}


@pytest.mark.gate("F-G19")
def test_no_plugins_are_loaded_so_nothing_downloads_at_start() -> None:
    assert rendered()["plugins"] == {}


def test_all_outgoing_requests_use_the_relay_with_verification() -> None:
    outgoing = rendered()["outgoing"]
    assert outgoing["proxies"] == {"all://": ["http://127.0.0.1:3128"]}
    assert outgoing["verify"] is True


def test_outgoing_requests_keep_http2_as_a_browser_does() -> None:
    assert rendered()["outgoing"]["enable_http2"] is True


def test_only_json_is_served_and_public_features_are_off() -> None:
    settings = rendered()
    assert settings["search"]["formats"] == ["json"]
    assert settings["server"]["limiter"] is False
    assert settings["server"]["image_proxy"] is False
    assert settings["general"]["enable_metrics"] is False


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"engines": []}, id="no-engines"),
        pytest.param({"engines": ["duckduckgo", "duckduckgo"]}, id="duplicate"),
        pytest.param({"engines": ["wiki\n  disabled: true"]}, id="newline"),
        pytest.param({"engines": ["DuckDuckGo"]}, id="upper-case"),
        pytest.param({"request_timeout": 0}, id="zero-timeout"),
        pytest.param({"request_timeout": 7.0}, id="timeout-above-maximum"),
    ],
)
def test_invalid_settings_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"engine|timeout"):
        rendered(**overrides)


INJECTION = 'x"\n plugins: {evil: 1}'


def test_values_cannot_change_the_document_structure() -> None:
    settings = rendered(secret_key=INJECTION)
    assert settings["plugins"] == {}
    assert settings["server"]["secret_key"] == INJECTION


def test_the_operator_contact_is_passed_through_unchanged() -> None:
    assert rendered(contact_url="mailto:operations@example.org")["general"]["contact_url"] == (
        "mailto:operations@example.org"
    )
    assert rendered(contact_url="none")["general"]["contact_url"] == "none"


def test_without_an_operator_contact_none_is_set() -> None:
    general = rendered()["general"]
    assert "contact_url" not in general
    assert rendered(contact_url=None)["general"] == general


def test_a_contact_value_cannot_change_the_document_structure() -> None:
    value = 'x", "plugins": {"evil": 1}, "y": "'
    settings = rendered(contact_url=value)
    assert settings["general"]["contact_url"] == value
    assert settings["plugins"] == {}


UNUSABLE_CONTACTS = [
    "",
    "x" * 513,
    "ops\r\nX-Injected: 1",
    "ops\x00",
    "ops\n",
    "op\u00e9",
    "ops\x85",
    "ops\u00a0x",
    "\U0001f600",
]


@pytest.mark.parametrize("value", UNUSABLE_CONTACTS)
def test_an_unusable_contact_value_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="contact"):
        rendered(contact_url=value)
