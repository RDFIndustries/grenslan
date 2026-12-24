"""Provider configuration schema and cross-field validation (PC-059, PC-060, F-G15)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from grenslan.config import provider_config
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config

from config_fixtures import IMPLEMENTATIONS, connected_config

pytestmark = pytest.mark.gate("F-G15")


def problems(config: dict[str, Any]) -> list[str]:
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_provider_config(config, IMPLEMENTATIONS)
    return [f"{p.location} {p.message}" for p in excinfo.value.problems]


def assert_problem(config: dict[str, Any], location: str, fragment: str) -> None:
    found = problems(config)
    assert any(item.startswith(location + " ") and fragment in item for item in found), found


def add_external_provider(config: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    provider = {
        "family": "search",
        "implementation": "academic",
        "enabled": True,
        "endpoint": {"url": "https://api.example.org/v1/"},
        "network_scope": "academic_api",
        "disclosure_scope": "search_queries",
        "limits": {},
    }
    provider.update(overrides)
    config["providers"]["academic_one"] = provider
    config["routing"]["search"].append("academic_one")
    return provider


def add_intelligence(config: dict[str, Any], *, enabled: bool = True, capabilities: list[str] | None = None) -> None:
    config["providers"]["vision"] = {
        "family": "intelligence",
        "implementation": "ollama",
        "enabled": enabled,
        "endpoint": {"url": "http://inference.internal:11434/"},
        "network_scope": "local_inference",
        "disclosure_scope": "local_only",
        "limits": {},
        "intelligence": {"model": "operator-model", "capabilities": capabilities or ["vision", "model_ocr"]},
    }
    config["routing"]["intelligence"] = ["vision"]


def add_model_ocr(config: dict[str, Any], intelligence_provider: str = "vision") -> None:
    config["providers"]["ocr_assisted"] = {
        "family": "ocr",
        "implementation": "tesseract",
        "enabled": True,
        "limits": {},
        "ocr": {"model_assisted": True, "intelligence_provider": intelligence_provider},
    }
    config["routing"]["ocr"] = ["ocr_assisted"]


def add_browser(config: dict[str, Any], *, default: str = "desktop", allowed: list[str] | None = None) -> None:
    config["browser_profiles"]["desktop"] = {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}
    config["providers"]["browser_main"] = {
        "family": "browser",
        "implementation": "chromium",
        "enabled": True,
        "network_scope": "public_web",
        "disclosure_scope": "search_queries",
        "limits": {},
        "browser": {
            "engine": "chromium",
            "controller": "playwright",
            "max_sessions": 2,
            "session_lifetime_ms": 300_000,
            "max_interactions": 50,
            "max_pages": 10,
            "max_screenshot_pixels": 8_000_000,
            "profile_selection": "default",
            "allowed_profiles": allowed if allowed is not None else ["desktop"],
            "default_profile": default,
        },
    }
    config["routing"]["browser"] = ["browser_main"]


def test_valid_connected_configuration_is_accepted() -> None:
    validated = validate_provider_config(connected_config(), IMPLEMENTATIONS)
    assert validated.deployment_mode == "connected"
    assert validated.routes("search") == ("searxng_local",)


def test_validated_configuration_is_immutable() -> None:
    validated = validate_provider_config(connected_config(), IMPLEMENTATIONS)
    with pytest.raises(TypeError):
        validated.providers["searxng_local"]["enabled"] = False  # type: ignore[index]


def test_valid_extended_configuration_is_accepted() -> None:
    config = connected_config()
    add_external_provider(config, adapter_settings={"contact_email": "ops@example.org"})
    config["optional_intelligence_enabled"] = True
    add_intelligence(config)
    add_model_ocr(config)
    add_browser(config)
    validate_provider_config(config, IMPLEMENTATIONS)


def test_unknown_top_level_key_is_rejected() -> None:
    config = connected_config()
    config["plugins"] = ["anything"]
    assert_problem(config, "/", "unknown property")


def test_missing_required_global_limit_is_rejected() -> None:
    config = connected_config()
    del config["limits"]["max_redirects"]
    assert_problem(config, "/limits", "required")


@pytest.mark.gate("F-G14")
def test_schema_problems_do_not_echo_values() -> None:
    config = connected_config()
    config["providers"]["searxng_local"]["limits"]["timeout_ms"] = "sk-not-a-number-secret"
    assert all("sk-not-a-number-secret" not in item for item in problems(config))


def test_unknown_implementation_is_rejected() -> None:
    config = connected_config()
    config["providers"]["http_direct"]["implementation"] = "downloaded_plugin"
    assert_problem(config, "/providers/http_direct/implementation", "not an approved installed implementation")


def test_implementation_family_must_match() -> None:
    config = connected_config()
    config["providers"]["http_direct"]["implementation"] = "chromium"
    assert_problem(config, "/providers/http_direct/implementation", "family")


def test_route_to_unknown_provider_is_rejected() -> None:
    config = connected_config()
    config["routing"]["search"].append("missing")
    assert_problem(config, "/routing/search/1", "unknown provider")


def test_route_family_must_match_provider_family() -> None:
    config = connected_config()
    config["routing"]["search"].append("http_direct")
    assert_problem(config, "/routing/search/1", "family")


def test_disabled_provider_may_remain_in_route() -> None:
    config = connected_config()
    config["providers"]["http_direct"]["enabled"] = False
    validated = validate_provider_config(config, IMPLEMENTATIONS)
    assert validated.routes("retrieval") == ()


@pytest.mark.parametrize("field", ["network_scope", "disclosure_scope"])
def test_scope_references_must_exist(field: str) -> None:
    config = connected_config()
    config["providers"]["searxng_local"][field] = "nonexistent"
    assert_problem(config, f"/providers/searxng_local/{field}", "unknown")


@pytest.mark.parametrize("family_provider", ["searxng_local", "http_direct"])
def test_enabled_network_capable_provider_requires_scopes(family_provider: str) -> None:
    config = connected_config()
    del config["providers"][family_provider]["network_scope"]
    del config["providers"][family_provider]["disclosure_scope"]
    assert_problem(config, f"/providers/{family_provider}", "network and disclosure scope")


@pytest.mark.gate("F-G14")
def test_credential_reference_must_exist() -> None:
    config = connected_config()
    add_external_provider(config, credential_ref="academic_key")
    assert_problem(config, "/providers/academic_one/credential_ref", "unknown")


@pytest.mark.gate("F-G14")
def test_credential_purpose_must_match_family() -> None:
    config = connected_config()
    config["credential_refs"]["academic_key"] = {
        "secret_ref": "academic_api_key",
        "network_scope": "academic_api",
        "purpose": "retrieval",
    }
    add_external_provider(config, credential_ref="academic_key")
    assert_problem(config, "/providers/academic_one/credential_ref", "purpose")


@pytest.mark.gate("F-G14")
def test_credential_destination_scope_must_match_provider_scope() -> None:
    config = connected_config()
    config["credential_refs"]["academic_key"] = {
        "secret_ref": "academic_api_key",
        "network_scope": "public_web",
        "purpose": "search",
    }
    add_external_provider(config, credential_ref="academic_key")
    assert_problem(config, "/providers/academic_one/credential_ref", "network scope")


def test_credential_scope_reference_must_exist() -> None:
    config = connected_config()
    config["credential_refs"]["academic_key"] = {
        "secret_ref": "academic_api_key",
        "network_scope": "nowhere",
        "purpose": "search",
    }
    assert_problem(config, "/credential_refs/academic_key/network_scope", "unknown")


@pytest.mark.parametrize(
    "url",
    [
        "https://user:sk-pass-secret@api.example.org/v1/",
        "https://api.example.org/v1/?api_key=sk-query-secret",
        "https://api.example.org/v1/?Token=sk-query-secret",
    ],
)
@pytest.mark.gate("F-G14")
def test_endpoint_must_not_carry_credentials(url: str) -> None:
    config = connected_config()
    add_external_provider(config, endpoint={"url": url})
    found = problems(config)
    assert any(item.startswith("/providers/academic_one/endpoint/url ") for item in found), found
    assert all("sk-" not in item for item in found)


@pytest.mark.gate("F-G13")
def test_endpoint_must_be_an_approved_destination_of_its_scope() -> None:
    config = connected_config()
    add_external_provider(config, endpoint={"url": "https://other.example.net/v1/"})
    assert_problem(config, "/providers/academic_one/endpoint/url", "destination")


def test_endpoint_port_must_match_destination() -> None:
    config = connected_config()
    add_external_provider(config, endpoint={"url": "https://api.example.org:8443/v1/"})
    assert_problem(config, "/providers/academic_one/endpoint/url", "destination")


def test_plain_http_endpoint_requires_scope_permission() -> None:
    config = connected_config()
    config["network_scopes"]["academic_api"]["destinations"][0]["scheme"] = "http"
    config["network_scopes"]["academic_api"]["destinations"][0]["port"] = 80
    add_external_provider(config, endpoint={"url": "http://api.example.org/v1/"})
    assert_problem(config, "/providers/academic_one/endpoint/url", "plain http")


def test_plain_http_destinations_must_be_local_network_destinations() -> None:
    config = connected_config()
    destination = config["network_scopes"]["academic_api"]["destinations"][0]
    destination.update(scheme="http", port=80, allow_private_address=False)
    config["network_scopes"]["academic_api"]["allow_outbound_http"] = True
    assert_problem(config, "/network_scopes/academic_api/destinations/0", "local network")
    destination["allow_private_address"] = True
    validate_provider_config(config, IMPLEMENTATIONS)


def _retrieval_plain_scope(config: dict[str, Any]) -> dict[str, Any]:
    scope = {
        "public_web": False,
        "allow_outbound_http": True,
        "destinations": [{"scheme": "http", "host": "plain.example.org", "port": 80, "allow_private_address": False}],
    }
    config["network_scopes"]["plain_sources"] = scope
    config["providers"]["http_direct"]["network_scope"] = "plain_sources"
    return scope


def test_public_http_destination_accepted_in_a_retrieval_only_scope() -> None:
    config = connected_config()
    _retrieval_plain_scope(config)
    validate_provider_config(config, IMPLEMENTATIONS)


def test_public_http_destination_rejected_when_a_non_retrieval_provider_shares_the_scope() -> None:
    config = connected_config()
    _retrieval_plain_scope(config)
    add_external_provider(config, network_scope="plain_sources", endpoint={"url": "https://api.example.org/v1/"})
    assert_problem(config, "/network_scopes/plain_sources/destinations/0", "retrieval")


def test_public_http_destination_rejected_in_an_unreferenced_scope() -> None:
    config = connected_config()
    _retrieval_plain_scope(config)
    config["providers"]["http_direct"]["network_scope"] = "public_web"
    assert_problem(config, "/network_scopes/plain_sources/destinations/0", "local network")


@pytest.mark.parametrize("mode", ["offline", "internal_only"])
def test_isolated_modes_deny_public_web_scopes(mode: str) -> None:
    config = connected_config()
    config["deployment_mode"] = mode
    assert_problem(config, "/providers/searxng_local/network_scope", mode)


def test_isolated_mode_accepts_providers_disabled_from_public_web() -> None:
    config = connected_config()
    config["deployment_mode"] = "offline"
    config["providers"]["searxng_local"]["enabled"] = False
    config["providers"]["http_direct"]["enabled"] = False
    validate_provider_config(config, IMPLEMENTATIONS)


def test_provider_limit_override_cannot_exceed_global_limit() -> None:
    config = connected_config()
    config["providers"]["searxng_local"]["limits"]["timeout_ms"] = 60_000
    assert_problem(config, "/providers/searxng_local/limits/timeout_ms", "global limit")


def test_adapter_settings_without_approved_schema_are_rejected() -> None:
    config = connected_config()
    config["providers"]["http_direct"]["adapter_settings"] = {"anything": True}
    assert_problem(config, "/providers/http_direct/adapter_settings", "no approved settings schema")


def test_adapter_settings_are_validated_against_closed_schema() -> None:
    config = connected_config()
    add_external_provider(config, adapter_settings={"contact_email": "ops@example.org", "extra": 1})
    assert_problem(config, "/providers/academic_one/adapter_settings", "unknown property")


def test_model_ocr_requires_existing_intelligence_provider() -> None:
    config = connected_config()
    config["optional_intelligence_enabled"] = True
    add_model_ocr(config, intelligence_provider="missing")
    assert_problem(config, "/providers/ocr_assisted/ocr/intelligence_provider", "unknown")


def test_model_ocr_requires_enabled_intelligence_provider() -> None:
    config = connected_config()
    config["optional_intelligence_enabled"] = True
    add_intelligence(config, enabled=False)
    add_model_ocr(config)
    assert_problem(config, "/providers/ocr_assisted/ocr/intelligence_provider", "enabled")


def test_model_ocr_requires_model_ocr_capability() -> None:
    config = connected_config()
    config["optional_intelligence_enabled"] = True
    add_intelligence(config, capabilities=["vision"])
    add_model_ocr(config)
    assert_problem(config, "/providers/ocr_assisted/ocr/intelligence_provider", "model_ocr")


def test_model_ocr_requires_optional_intelligence_switch() -> None:
    config = connected_config()
    add_intelligence(config)
    add_model_ocr(config)
    assert_problem(config, "/providers/ocr_assisted/ocr/intelligence_provider", "optional_intelligence_enabled")


def test_browser_default_profile_must_be_allowed() -> None:
    config = connected_config()
    add_browser(config, default="mobile")
    assert_problem(config, "/providers/browser_main/browser/default_profile", "allowed_profiles")


def test_browser_allowed_profile_must_exist() -> None:
    config = connected_config()
    add_browser(config, allowed=["desktop", "mobile"])
    assert_problem(config, "/providers/browser_main/browser/allowed_profiles/1", "unknown")


BROWSER_SETTINGS = "/providers/browser_main/browser"


def test_browser_max_sessions_per_context_is_accepted() -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["max_sessions_per_context"] = 1
    validate_provider_config(config, IMPLEMENTATIONS)


def test_browser_max_sessions_per_context_above_max_sessions_is_rejected() -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["max_sessions_per_context"] = 3
    assert_problem(config, f"{BROWSER_SETTINGS}/max_sessions_per_context", "max_sessions")


def test_browser_max_sessions_per_context_above_per_application_is_rejected() -> None:
    config = connected_config()
    add_browser(config)
    settings = config["providers"]["browser_main"]["browser"]
    settings["max_sessions"] = 5
    settings["max_sessions_per_application"] = 2
    settings["max_sessions_per_context"] = 3
    assert_problem(config, f"{BROWSER_SETTINGS}/max_sessions_per_context", "max_sessions_per_application")


def test_browser_max_sessions_per_context_zero_is_rejected_by_schema() -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["max_sessions_per_context"] = 0
    assert_problem(config, f"{BROWSER_SETTINGS}/max_sessions_per_context", "minimum")


def test_both_provider_config_schema_copies_are_identical() -> None:
    root = Path(__file__).resolve().parents[3]
    documented = root / "docs" / "contracts" / "PROVIDER_CONFIG_SCHEMA.json"
    packaged = root / "src" / "grenslan" / "config" / "PROVIDER_CONFIG_SCHEMA.json"
    assert documented.read_bytes() == packaged.read_bytes()


def test_browser_profile_engine_must_match() -> None:
    config = connected_config()
    add_browser(config)
    config["browser_profiles"]["desktop"]["engine"] = "webkit"
    assert_problem(config, "/providers/browser_main/browser/allowed_profiles/0", "engine")


def test_all_problems_are_reported_together() -> None:
    config = connected_config()
    config["routing"]["search"].append("missing")
    config["providers"]["searxng_local"]["limits"]["timeout_ms"] = 60_000
    assert len(problems(config)) == 2


def test_browser_profile_viewport_must_fit_screen() -> None:
    config = connected_config()
    config["browser_profiles"]["tiny"] = {
        "engine": "chromium",
        "viewport": {"width": 1280, "height": 800},
        "screen": {"width": 1024, "height": 800},
    }
    assert_problem(config, "/browser_profiles/tiny/viewport", "screen")


def test_browser_profile_locale_must_be_well_formed() -> None:
    config = connected_config()
    config["browser_profiles"]["odd"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "locale": "en_US",
    }
    assert_problem(config, "/browser_profiles/odd/locale", "BCP 47")


def test_valid_browser_profile_with_screen_and_locale_is_accepted() -> None:
    config = connected_config()
    config["browser_profiles"]["ok"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "screen": {"width": 800, "height": 600},
        "locale": "en-US",
    }
    validate_provider_config(config, IMPLEMENTATIONS)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_agent", "Mozilla/5.0"),
        ("screen", {"width": 1920, "height": 1080}),
        ("device_scale_factor", 2),
        ("hardware_concurrency", 4),
    ],
)
def test_a_persona_profile_may_not_set_what_the_persona_decides(field: str, value: object) -> None:
    config = connected_config()
    config["browser_profiles"]["persona"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "persona": {"seed": 1001, "platform": "windows"},
        field: value,
    }
    assert_problem(config, f"/browser_profiles/persona/{field}", "persona")


@pytest.mark.parametrize("seed", [0, 2_147_483_648])
def test_a_persona_seed_out_of_range_is_refused_by_the_schema(seed: int) -> None:
    config = connected_config()
    config["browser_profiles"]["persona"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "persona": {"seed": seed},
    }
    assert problems(config)


def test_a_valid_persona_profile_is_accepted() -> None:
    config = connected_config()
    config["browser_profiles"]["persona"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "locale": "de-DE",
        "timezone": "America/New_York",
        "persona": {"seed": 1001, "platform": "macos"},
    }
    validate_provider_config(config, IMPLEMENTATIONS)


@pytest.mark.gate("R-G05")
def test_browser_profile_unsupported_option_is_rejected() -> None:
    config = connected_config()
    config["browser_profiles"]["located"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "geolocation": {"latitude": 0, "longitude": 0},
    }
    assert_problem(config, "/browser_profiles/located", "unknown property")


def test_browser_profile_timezone_must_be_a_known_iana_zone() -> None:
    config = connected_config()
    config["browser_profiles"]["elsewhere"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "timezone": "Mars/Olympus_Mons",
    }
    assert_problem(config, "/browser_profiles/elsewhere/timezone", "IANA")
    config["browser_profiles"]["elsewhere"]["timezone"] = "Europe/Berlin"
    validate_provider_config(config, IMPLEMENTATIONS)


def test_browser_profile_timezone_is_not_checked_without_time_zone_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_config, "available_timezones", set)
    config = connected_config()
    config["browser_profiles"]["elsewhere"] = {
        "engine": "chromium",
        "viewport": {"width": 800, "height": 600},
        "timezone": "Mars/Olympus_Mons",
    }
    validate_provider_config(config, IMPLEMENTATIONS)


def test_cache_artifact_lifetime_grace_and_per_application_cap_are_optional() -> None:
    config = connected_config()
    assert "artifact_retain_after_delivery_ms" not in config["cache"]
    assert "max_artifact_bytes_per_application" not in config["cache"]
    validate_provider_config(config, IMPLEMENTATIONS)


def test_cache_artifact_fields_are_accepted() -> None:
    config = connected_config()
    config["cache"]["artifact_retain_after_delivery_ms"] = 0
    config["cache"]["max_artifact_bytes_per_application"] = config["cache"]["max_bytes"]
    validate_provider_config(config, IMPLEMENTATIONS)


def test_per_application_artifact_cap_over_the_artifact_total_is_rejected() -> None:
    config = connected_config()
    config["cache"]["max_artifact_bytes"] = config["cache"]["max_bytes"] // 2
    config["cache"]["max_artifact_bytes_per_application"] = config["cache"]["max_artifact_bytes"] + 1
    assert_problem(config, "/cache/max_artifact_bytes_per_application", "max_artifact_bytes")


def test_per_application_artifact_cap_may_exceed_the_search_cache_limit() -> None:
    config = connected_config()
    config["cache"]["max_artifact_bytes"] = config["cache"]["max_bytes"] * 2
    config["cache"]["max_artifact_bytes_per_application"] = config["cache"]["max_bytes"] + 1
    validate_provider_config(config, IMPLEMENTATIONS)


def test_missing_max_artifact_bytes_names_a_recommended_value() -> None:
    config = connected_config()
    del config["cache"]["max_artifact_bytes"]
    config["cache"]["max_bytes"] = 123_456
    assert problems(config) == [
        "/cache/max_artifact_bytes cache.max_artifact_bytes is required: the bytes retained artifacts (documents,"
        " images, PDFs, captures) may use in total, separate from the search cache; recommended starting value:"
        " 123456"
    ]


def test_missing_max_artifact_bytes_never_repeats_an_invalid_max_bytes() -> None:
    config = connected_config()
    del config["cache"]["max_artifact_bytes"]
    config["cache"]["max_bytes"] = "sk-not-a-number"
    found = problems(config)
    assert all("sk-not-a-number" not in item for item in found), found
    assert_problem(config, "/cache/max_artifact_bytes", "cache.max_artifact_bytes is required")
    assert_problem(config, "/cache/max_bytes", "type")


def test_missing_max_artifact_bytes_beside_another_missing_field_is_reported_like_it() -> None:
    # A required-property error does not say which property it is about, so neither is singled out.
    config = connected_config()
    del config["cache"]["max_artifact_bytes"]
    del config["cache"]["max_bytes"]
    assert problems(config) == ["/cache required property missing", "/cache required property missing"]


def test_zero_max_artifact_bytes_is_rejected() -> None:
    config = connected_config()
    config["cache"]["max_artifact_bytes"] = 0
    assert_problem(config, "/cache/max_artifact_bytes", "minimum")


def test_negative_retain_after_delivery_is_rejected() -> None:
    config = connected_config()
    config["cache"]["artifact_retain_after_delivery_ms"] = -1
    assert_problem(config, "/cache/artifact_retain_after_delivery_ms", "minimum")


def test_zero_per_application_artifact_bytes_is_rejected() -> None:
    config = connected_config()
    config["cache"]["max_artifact_bytes_per_application"] = 0
    assert_problem(config, "/cache/max_artifact_bytes_per_application", "minimum")


def test_background_write_hosts_accepts_exact_hosts() -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["background_write_hosts"] = [
        "a1.api.bbc.com",
        "collector.github.com",
    ]
    validate_provider_config(config, IMPLEMENTATIONS)


@pytest.mark.parametrize(
    "entry", ["*.bbc.com", "https://a.com", "a.com:443", "a.com/x", "A.com", "localhost", "a.com.", "-a.com"]
)
def test_background_write_hosts_refuses_a_malformed_entry(entry: str) -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["background_write_hosts"] = ["ok.example.com", entry]
    assert any(p.startswith("/providers/browser_main/browser/background_write_hosts/1") for p in problems(config))


@pytest.mark.parametrize("entry", ["1.2.3.4", "10.0.0.255"])
def test_background_write_hosts_refuses_an_ip_address(entry: str) -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["background_write_hosts"] = [entry]
    assert_problem(config, "/providers/browser_main/browser/background_write_hosts/0", "IP address")


@pytest.mark.parametrize(
    "hosts", [["a.example.com", "a.example.com"], [f"h{index}.example.com" for index in range(1001)]]
)
def test_background_write_hosts_refuses_duplicates_and_too_many(hosts: list[str]) -> None:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["background_write_hosts"] = hosts
    assert any(p.startswith("/providers/browser_main/browser/background_write_hosts") for p in problems(config))


def test_provider_checks_default_to_a_minute_and_ten_minutes() -> None:
    config = validate_provider_config(connected_config(), IMPLEMENTATIONS)
    assert config.health_checks() == (60.0, 600.0)


def test_provider_checks_take_the_configured_times() -> None:
    data = connected_config()
    data["health"] = {"check_interval_ms": 5000, "max_retry_interval_ms": 20000}
    assert validate_provider_config(data, IMPLEMENTATIONS).health_checks() == (5.0, 20.0)


def test_a_zero_interval_turns_provider_checks_off() -> None:
    data = connected_config()
    data["health"] = {"check_interval_ms": 0}
    assert validate_provider_config(data, IMPLEMENTATIONS).health_checks() is None


def test_an_interval_beyond_the_default_longest_wait_raises_it() -> None:
    data = connected_config()
    data["health"] = {"check_interval_ms": 900000}
    assert validate_provider_config(data, IMPLEMENTATIONS).health_checks() == (900.0, 900.0)


@pytest.mark.parametrize("interval", [1, 4999, 86400001, -1])
def test_an_interval_outside_its_range_is_rejected(interval: int) -> None:
    data = connected_config()
    data["health"] = {"check_interval_ms": interval}
    assert problems(data)[0].startswith("/health/check_interval_ms ")


def test_a_longest_wait_below_the_interval_is_rejected() -> None:
    data = connected_config()
    data["health"] = {"check_interval_ms": 60000, "max_retry_interval_ms": 30000}
    assert_problem(data, "/health/max_retry_interval_ms", "check_interval_ms")


def test_an_unknown_provider_check_setting_is_rejected() -> None:
    data = connected_config()
    data["health"] = {"interval": 5}
    assert any(item.startswith("/health") for item in problems(data))
