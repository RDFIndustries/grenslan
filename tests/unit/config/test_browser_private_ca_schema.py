"""Browser providers accept an operator-approved private CA reference (PC-036, T-514)."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.config.provider_config import ConfigValidationError, validate_provider_config

from config_fixtures import IMPLEMENTATIONS, connected_config

from test_provider_config import add_browser

pytestmark = pytest.mark.gate("F-G15")

LOCATION = "/providers/browser_main/browser/private_ca_ref"


def browser_config(private_ca_ref: str) -> dict[str, Any]:
    config = connected_config()
    add_browser(config)
    config["providers"]["browser_main"]["browser"]["private_ca_ref"] = private_ca_ref
    return config


def test_browser_settings_accept_a_private_ca_ref() -> None:
    validate_provider_config(browser_config("lab-ca"), IMPLEMENTATIONS)


@pytest.mark.parametrize("reference", ["../ca.pem", "Lab CA"])
def test_browser_private_ca_ref_must_be_a_reference_name(reference: str) -> None:
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_provider_config(browser_config(reference), IMPLEMENTATIONS)
    assert [problem.location for problem in excinfo.value.problems] == [LOCATION]
