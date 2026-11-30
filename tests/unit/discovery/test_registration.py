"""Registration of the specialized discovery providers (PC-004, PC-019) and secrets at startup (PC-022)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from outbound_fixtures import fixture_server

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.config.secrets import SecretStore
from grenslan.contracts.registry import ToolRegistry
from grenslan.discovery import arxiv, pubmed
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.registry import ProviderRegistrationError
from grenslan.providers.runtime import ProviderSet
from grenslan.service.capabilities import CapabilitiesHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.profiles import profile_tools

from discovery_fixtures import context, request

pytestmark = pytest.mark.gate("F-G09")

SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
ADAPTERS = ("arxiv", "crossref", "pubmed", "openalex", "github")


def sample() -> dict[str, Any]:
    return read_config_data(SAMPLE)


def with_github_token(data: dict[str, Any]) -> dict[str, Any]:
    data = copy.deepcopy(data)
    data["credential_refs"]["github_token"] = {
        "secret_ref": "github_token",
        "network_scope": "github_api",
        "purpose": "search",
    }
    data["providers"]["github"].update(
        credential_ref="github_token", disclosure_scope="search_queries_with_credentials"
    )
    return data


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_each_adapter_in_the_sample_registers_when_enabled(adapter: str) -> None:
    registry = builtin_registry()
    data = sample()
    data["providers"][adapter]["enabled"] = True
    config = validate_provider_config(data, registry.specs())
    registry.check(config)  # verifies the declaration and the dependency manifest, notices included
    assert config.providers[adapter]["enabled"]


def test_the_sample_github_token_variant_registers() -> None:
    registry = builtin_registry()
    data = with_github_token(sample())
    data["providers"]["github"]["enabled"] = True
    registry.check(validate_provider_config(data, registry.specs()))


def test_a_credential_for_a_provider_that_takes_none_is_refused_at_registration() -> None:
    registry = builtin_registry()
    data = with_github_token(sample())
    data["credential_refs"]["github_token"]["network_scope"] = "arxiv_api"
    data["providers"]["github"].pop("credential_ref")
    data["providers"]["arxiv"].update(
        enabled=True, credential_ref="github_token", disclosure_scope="search_queries_with_credentials"
    )
    with pytest.raises(ProviderRegistrationError, match="does not use a credential"):
        registry.check(validate_provider_config(data, registry.specs()))


@pytest.mark.gate("F-G14")
async def test_a_token_from_the_secrets_directory_reaches_the_api(tmp_path: Path) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o755)
    secrets.chmod(0o755)
    (secrets / "github_token").write_text("fixture-token-from-file\n")
    (secrets / "github_token").chmod(0o400)
    with fixture_server() as server:
        server.routes.responses["/search/repositories?q=grenslan&per_page=10&page=1"] = (
            200, [], b'{"total_count": 0, "incomplete_results": false, "items": []}',
        )  # fmt: skip
        data = with_github_token(sample())
        data["providers"]["github"].update(enabled=True, endpoint={"url": f"http://127.0.0.1:{server.port}"})
        data["network_scopes"]["github_api"] = {
            "public_web": False,
            "allow_outbound_http": True,
            "destinations": [
                {"scheme": "http", "host": "127.0.0.1", "port": server.port, "allow_private_address": True}
            ],
        }
        data["routing"]["search"] = ["github"]
        data["providers"] = {"github": data["providers"]["github"]}
        registry = builtin_registry()
        providers = await ProviderSet.start(
            validate_provider_config(data, registry.specs()), registry, SecretStore(secrets), resolver=system_resolver
        )
        try:
            assert providers.state("github") == "ready"
            outcome = await providers.provider("github").search(request("grenslan", category="software"), context())
        finally:
            await providers.shutdown()
    assert outcome.outcome == "completed", outcome.issues
    assert server.routes.seen[-1].headers["authorization"] == "Bearer fixture-token-from-file"


@pytest.mark.gate("F-G14")
async def test_without_a_readable_secret_the_provider_is_unavailable(tmp_path: Path) -> None:
    data = with_github_token(sample())
    data["providers"] = {"github": {**data["providers"]["github"], "enabled": True}}
    data["routing"]["search"] = ["github"]
    registry = builtin_registry()
    providers = await ProviderSet.start(
        validate_provider_config(data, registry.specs()), registry, SecretStore(tmp_path), resolver=system_resolver
    )
    try:
        assert providers.state("github") == "unavailable"
        (issue,) = providers.health("github").issues
        assert issue.message == "the provider's credential: the secret 'github_token' cannot be read"
    finally:
        await providers.shutdown()


async def test_capability_discovery_shows_the_provider_notices() -> None:
    registry = builtin_registry()
    data = sample()
    data["providers"] = {name: {**data["providers"][name], "enabled": True} for name in ("arxiv", "pubmed")}
    data["routing"]["search"] = ["arxiv", "pubmed"]
    providers = await ProviderSet.start(
        validate_provider_config(data, registry.specs()), registry, resolver=system_resolver
    )
    try:
        handler = CapabilitiesHandler(
            registry=ToolRegistry.load(),
            providers=providers,
            requirements={"capabilities_get": (), "web_search": ("search.query",)},
            profile_name="full",
            profile=profile_tools("full"),
            limits={},
        )
        caller = InvocationContext("app-a", None, None, None, permissions=frozenset({"web_search"}))
        outcome = await handler(Invocation("r", "capabilities_get", {"tools": ["web_search"]}, caller))
    finally:
        await providers.shutdown()
    assert outcome.result is not None
    (entry,) = outcome.result["capabilities"]
    assert entry["status"] == "enabled"
    assert arxiv.ACKNOWLEDGEMENT in entry["limitations"]
    assert pubmed.NCBI_NOTICE in entry["limitations"]
