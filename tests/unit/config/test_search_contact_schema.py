"""The bundled SearXNG accepts an operator's contact value; an external deployment does not (PC-013, T-519)."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.config.provider_config import ConfigValidationError, validate_provider_config

from config_fixtures import IMPLEMENTATIONS, connected_config

pytestmark = pytest.mark.gate("F-G15", "F-G06")

LOCATION = "/providers/searxng_local/search/contact_url"


def search_config(contact_url: str, *, deployment: str = "internal") -> dict[str, Any]:
    config = connected_config()
    provider = config["providers"]["searxng_local"]
    provider["search"] = {"deployment": deployment, "contact_url": contact_url}
    if deployment == "external":
        provider["endpoint"] = {"url": "https://api.example.org/searxng"}
        provider["network_scope"] = "academic_api"
    return config


@pytest.mark.parametrize(
    "value",
    [
        "https://operator.example.org/contact",
        "mailto:operations@example.org",
        "none",
        "x",
        "a value of the operator's own choosing, with spaces and punctuation: ok?",
        "x" * 512,
    ],
)
def test_a_bundled_deployment_accepts_any_printable_ascii_contact_value(value: str) -> None:
    validated = validate_provider_config(search_config(value), IMPLEMENTATIONS)
    assert validated.providers["searxng_local"]["search"]["contact_url"] == value


def test_without_a_contact_value_the_configuration_is_valid() -> None:
    validate_provider_config(connected_config(), IMPLEMENTATIONS)


def test_an_external_deployment_rejects_a_contact_value() -> None:
    external = search_config("https://operator.example.org/contact", deployment="external")
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_provider_config(external, IMPLEMENTATIONS)
    assert [problem.location for problem in excinfo.value.problems] == [LOCATION]


def test_an_external_deployment_without_a_contact_value_remains_valid() -> None:
    external = search_config("unused", deployment="external")
    del external["providers"]["searxng_local"]["search"]["contact_url"]
    validate_provider_config(external, IMPLEMENTATIONS)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="empty"),
        pytest.param("x" * 513, id="too-long"),
        pytest.param("ops@example.org\r\nX-Injected: 1", id="crlf"),
        pytest.param("ops\x00example", id="nul"),
        pytest.param("ops\texample", id="tab"),
        pytest.param("ops\x7fexample", id="delete"),
        pytest.param("ops@example.org\n", id="trailing-newline"),
        pytest.param("op\u00e9rateur", id="accented-letter"),
        pytest.param("ops\x85example", id="c1-control"),
        pytest.param("ops\u00a0example", id="no-break-space"),
        pytest.param("ops \U0001f600", id="emoji"),
    ],
)
def test_an_empty_overlong_or_non_ascii_value_is_rejected(value: str) -> None:
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_provider_config(search_config(value), IMPLEMENTATIONS)
    assert {problem.location for problem in excinfo.value.problems} == {LOCATION}
    assert all(value not in problem.message for problem in excinfo.value.problems if value)
