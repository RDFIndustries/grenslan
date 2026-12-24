"""Registration of the direct HTTP(S) retrieval provider (PC-004, PC-019)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_implementations, builtin_registry
from grenslan.providers.registry import ProviderRegistrationError
from grenslan.retrieval import http

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"


def with_direct(**overrides: Any) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["network_scopes"]["retrieval_sources"] = {
        "public_web": True,
        "allow_outbound_http": True,
        "destinations": [{"scheme": "http", "host": "plain.example.org", "port": 80, "allow_private_address": False}],
    }
    provider = {
        "family": "retrieval",
        "implementation": "direct-http",
        "enabled": True,
        "network_scope": "retrieval_sources",
        "disclosure_scope": "search_queries",
        "limits": {},
        "adapter_settings": {"decode_content": True, "max_expansion_ratio": 200},
    }
    provider.update(overrides)
    data["providers"]["direct"] = provider
    data["routing"]["retrieval"] = ["direct"]
    return data


def register(data: dict[str, Any]) -> None:
    registry = builtin_registry()
    registry.check(validate_provider_config(data, registry.specs()))


def test_listed_in_builtin_implementations() -> None:
    listed = {item.implementation_id: item for item in builtin_implementations()}
    assert listed["direct-http"].family == "retrieval"


def test_manifest_validates() -> None:
    register(with_direct())  # verifies the declaration and the dependency manifest


def test_the_provider_declares_retrieval_http() -> None:
    registry = builtin_registry()
    config = validate_provider_config(with_direct(), registry.specs())
    provider, description = registry.create("direct", config, resolver=system_resolver)
    assert [item.capability for item in description.capabilities] == ["retrieval.http"]
    assert description.capabilities[0].limitations == http.KNOWN_LIMITATIONS
    assert callable(provider.retrieve)  # type: ignore[attr-defined]


def test_credential_ref_is_refused_at_load() -> None:
    data = with_direct(credential_ref="source_login", disclosure_scope="search_queries_with_credentials")
    data["credential_refs"]["source_login"] = {
        "secret_ref": "source_login",
        "network_scope": "retrieval_sources",
        "purpose": "retrieval",
    }
    with pytest.raises(ProviderRegistrationError, match="does not send credentials"):
        register(data)


def test_requires_external_disclosure() -> None:
    data = with_direct()
    data["disclosure_scopes"]["search_queries"]["allow_external"] = False
    with pytest.raises(ProviderRegistrationError, match="external"):
        register(data)


def test_unknown_adapter_settings_are_refused() -> None:
    with pytest.raises(ConfigValidationError) as error:
        register(with_direct(adapter_settings={"follow_everything": True}))
    assert any("adapter_settings" in problem.location for problem in error.value.problems)
