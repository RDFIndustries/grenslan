"""Browser providers accept an operator-approved private CA reference (PC-036, T-514)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_provider_config import add_browser

from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.config.secrets import SecretStore
from grenslan.server.runner import private_ca_problems

from config_fixtures import IMPLEMENTATIONS, connected_config
from tls_fixtures import make_tls_material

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


def secrets_with(tmp_path: Path, name: str, content: bytes) -> SecretStore:
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / name
    path.write_bytes(content)
    path.chmod(0o600)
    return SecretStore(directory)


def test_a_readable_private_ca_passes_configuration(tmp_path: Path) -> None:
    material = make_tls_material(tmp_path)
    secrets = secrets_with(tmp_path, "lab-ca", material.ca_file.read_bytes())
    config = validate_provider_config(browser_config("lab-ca"), IMPLEMENTATIONS)
    assert private_ca_problems(config, secrets) == []


@pytest.mark.parametrize("content", [None, b"not a certificate"], ids=["missing", "not-a-ca"])
def test_an_unusable_private_ca_fails_configuration(tmp_path: Path, content: bytes | None) -> None:
    """PC-036: a reference that cannot be read, or that holds no CA certificate, fails configuration."""
    secrets = secrets_with(tmp_path, "other", b"") if content is None else secrets_with(tmp_path, "lab-ca", content)
    config = validate_provider_config(browser_config("lab-ca"), IMPLEMENTATIONS)
    assert [problem.location for problem in private_ca_problems(config, secrets)] == [LOCATION]
