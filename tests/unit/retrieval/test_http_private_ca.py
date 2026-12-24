"""A private certificate authority for direct HTTP retrieval (PC-019, T-473).

An instance trusts the CA its ``adapter_settings.private_ca_ref`` names in addition to the public roots, never in
their place; a reference that cannot be read fails configuration; and the setting admits no destination the network
scope does not.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from outbound_fixtures import StaticResolver, fixture_server
from retrieval_fixtures import MIB, budget, context

from grenslan.config.provider_config import ConfigValidationError, validate_provider_config
from grenslan.config.secrets import SecretStore
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import RetrievalRequest
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.retrieval.staging import RequestStaging
from grenslan.server.runner import private_ca_problems

from discovery_fixtures import lifecycle
from fixture_providers import fixture_config
from tls_fixtures import make_tls_material

pytestmark = [pytest.mark.anyio, pytest.mark.gate("I-G03")]


def config(port: int, **adapter: Any) -> dict[str, Any]:
    data = copy.deepcopy(fixture_config())
    data["network_scopes"]["internal_sites"] = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [
            {"scheme": "https", "host": "docs.internal.test", "port": port, "allow_private_address": True}
        ],
    }
    data["disclosure_scopes"]["pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    data["providers"]["direct"] = {
        "family": "retrieval",
        "implementation": "direct-http",
        "enabled": True,
        "network_scope": "internal_sites",
        "disclosure_scope": "pages",
        "limits": {},
        "adapter_settings": adapter,
    }
    data["routing"]["retrieval"] = ["direct"]
    return data


def made(directory: Path) -> Path:
    directory.mkdir()
    return directory


def secrets_with(tmp_path: Path, name: str, content: bytes) -> SecretStore:
    directory = tmp_path / "secrets"
    directory.mkdir(mode=0o700, exist_ok=True)
    (directory / name).write_bytes(content)
    (directory / name).chmod(0o600)
    return SecretStore(directory)


async def retrieve(provider: Any, url: str, tmp_path: Path) -> Any:
    tmp_path.mkdir(exist_ok=True)
    async with RequestStaging(max_temp_bytes=16 * MIB, root=tmp_path) as staging:
        with budget() as handle:
            return await provider.retrieve(RetrievalRequest(url=url, freshness="default"), context(staging, handle))


async def created(data: dict[str, Any], secrets: SecretStore) -> DirectHttpProvider:
    registry = builtin_registry()
    resolver = StaticResolver({"docs.internal.test": ["127.0.0.1"], "elsewhere.internal.test": ["127.0.0.1"]})
    provider, _ = registry.create(
        "direct", validate_provider_config(data, registry.specs()), secrets, resolver=resolver
    )
    assert isinstance(provider, DirectHttpProvider)
    started = await provider.initialize(lifecycle())
    assert started.outcome == "completed", started.issues
    return provider


async def test_a_site_signed_by_the_private_ca_is_retrieved_only_with_the_reference(tmp_path: Path) -> None:
    tls = make_tls_material(made(tmp_path / "tls"), hostnames=("docs.internal.test",))
    secrets = secrets_with(tmp_path, "internal_ca.pem", tls.ca_file.read_bytes())
    with fixture_server(tls) as origin:
        origin.routes.responses["/report"] = (200, [("Content-Type", "text/plain")], b"internal report")
        url = f"https://docs.internal.test:{origin.port}/report"
        trusting = await created(config(origin.port, private_ca_ref="internal_ca.pem"), secrets)
        trusted = await retrieve(trusting, url, tmp_path / "a")
        public_only = await created(config(origin.port), secrets)
        refused = await retrieve(public_only, url, tmp_path / "b")
    assert trusted.outcome == "completed", trusted.issues
    assert refused.outcome == "failed"
    assert [(issue.code, issue.message) for issue in refused.issues] == [("network_error", "TLS verification failed")]


async def test_the_private_ca_is_added_to_the_public_roots_not_put_in_their_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CA standing in for the public roots (``SSL_CERT_FILE``) and the private CA both verify their sites."""
    public = make_tls_material(made(tmp_path / "public"), hostnames=("docs.internal.test",))
    private = make_tls_material(made(tmp_path / "private"), hostnames=("docs.internal.test",))
    monkeypatch.setenv("SSL_CERT_FILE", str(public.ca_file))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    secrets = secrets_with(tmp_path, "internal_ca.pem", private.ca_file.read_bytes())
    outcomes = []
    for material in (public, private):
        with fixture_server(material) as origin:
            provider = await created(config(origin.port, private_ca_ref="internal_ca.pem"), secrets)
            result = await retrieve(
                provider, f"https://docs.internal.test:{origin.port}/", tmp_path / material.ca_file.parent.name
            )
            outcomes.append(result.outcome)
    assert outcomes == ["completed", "completed"]


async def test_the_reference_admits_no_destination_the_scope_does_not(tmp_path: Path) -> None:
    tls = make_tls_material(made(tmp_path / "tls"), hostnames=("elsewhere.internal.test",))
    secrets = secrets_with(tmp_path, "internal_ca.pem", tls.ca_file.read_bytes())
    with fixture_server(tls) as origin:
        provider = await created(config(origin.port, private_ca_ref="internal_ca.pem"), secrets)
        result = await retrieve(provider, f"https://elsewhere.internal.test:{origin.port}/", tmp_path / "a")
        assert origin.routes.seen == []
        assert origin.routes.connections == 0
    assert result.outcome == "failed"
    assert [issue.code for issue in result.issues] == ["invalid_request"]


@pytest.mark.parametrize("content", [b"not a certificate", None], ids=["not_a_ca", "missing"])
def test_a_reference_that_cannot_serve_fails_configuration(tmp_path: Path, content: bytes | None) -> None:
    secrets = (
        secrets_with(tmp_path, "internal_ca.pem", content)
        if content is not None
        else secrets_with(tmp_path, "other", b"x")
    )
    registry = builtin_registry()
    providers = validate_provider_config(config(443, private_ca_ref="internal_ca.pem"), registry.specs())
    problems = private_ca_problems(providers, secrets)
    assert [problem.location for problem in problems] == ["/providers/direct/adapter_settings/private_ca_ref"]


def test_the_reference_is_a_reference_name(tmp_path: Path) -> None:
    registry = builtin_registry()
    with pytest.raises(ConfigValidationError) as raised:
        validate_provider_config(config(443, private_ca_ref="../etc/ca.pem"), registry.specs())
    assert [problem.location for problem in raised.value.problems] == [
        "/providers/direct/adapter_settings/private_ca_ref"
    ]


async def test_an_unusable_reference_leaves_the_instance_unavailable_and_retrieving_nothing(tmp_path: Path) -> None:
    secrets = secrets_with(tmp_path, "internal_ca.pem", b"not a certificate")
    registry = builtin_registry()
    providers = validate_provider_config(config(443, private_ca_ref="internal_ca.pem"), registry.specs())
    provider, _ = registry.create("direct", providers, secrets, resolver=StaticResolver({}))
    started = await provider.initialize(lifecycle())
    assert started.outcome == "failed"
    assert (await provider.health(lifecycle())).state == "unavailable"
    result = await retrieve(provider, "https://docs.internal.test/", tmp_path / "a")
    assert [issue.code for issue in result.issues] == ["provider_unavailable"]
