"""Credentials and a private CA for an approved external SearXNG instance (T-423, PC-022, PC-023).

The credential is sent only to the configured instance, as a bearer token, and
never across a redirect; the private CA is the only trust used to verify the
instance. Both are read from the secrets directory when the provider
initializes and are never quoted in messages.
"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from cryptography import x509
from outbound_fixtures import FixtureServer, fixture_server

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.config.secrets import SecretStore, SecretUnavailable
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import LifecycleContext, Limits, ProviderExecutionContext, SearchRequest
from grenslan.providers.registry import ConfigurationProblem, InstanceSettings
from grenslan.providers.runtime import ProviderSet
from grenslan.searxng import provider as searxng
from grenslan.searxng.provider import SearxngProvider
from grenslan.service.execution import LEDGER, InvocationBudget

from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.gate("F-G06", "F-G14")

TOKEN = "searx-fixture-token-0123456789"  # noqa: S105 - a fixture, not a credential
SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
LIMITS = {"timeout_ms": 10_000, "max_download_bytes": 1_000_000, "max_concurrency": 4}
DISCLOSURE = {
    "allow_query": True,
    "allow_document_content": False,
    "allow_images": False,
    "allow_credentials": True,
    "allow_external": True,
}
OPEN_BUDGET = InvocationBudget(deadline=0.0, download_bytes=1 << 40, output_bytes=1)
PAGE = json.dumps(
    {"results": [{"url": "https://a.test/", "title": "A", "engine": "duckduckgo", "category": "general"}]}
)


def _fresh(directory: Path) -> Path:
    directory.mkdir()
    return directory


class _Cancellation:
    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await anyio.sleep_forever()


@pytest.fixture
def material(tmp_path: Path) -> TlsMaterial:
    return make_tls_material(tmp_path)


@pytest.fixture
def server(material: TlsMaterial) -> Iterator[FixtureServer]:
    with fixture_server(tls=material) as running:
        running.routes.responses["/searxng/search"] = (200, [("Content-Type", "application/json")], PAGE.encode())
        running.routes.responses["/searxng/healthz"] = (200, [], b"OK")
        yield running


def scope(server: FixtureServer) -> dict[str, Any]:
    return {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": "localhost", "port": server.port, "allow_private_address": True}],
    }


def provider(
    server: FixtureServer,
    *,
    secret: Any = None,
    private_ca: Any = None,
    scheme: str = "https",
    disclosure: dict[str, bool] = DISCLOSURE,
) -> SearxngProvider:
    endpoint: dict[str, Any] = {"url": f"{scheme}://localhost:{server.port}/searxng"}
    settings: dict[str, Any] = {
        "family": "search",
        "implementation": "searxng",
        "enabled": True,
        "limits": {},
        "search": {"deployment": "external", "upstream_engines": ["duckduckgo"]},
        "adapter_settings": {"categories": ["general"], "engine_timeout_ms": 3000},
        "endpoint": endpoint,
    }
    if secret is not None:
        settings["credential_ref"] = "searx_token"
    if private_ca is not None:
        endpoint["private_ca_ref"] = "searx_ca"
    instance = InstanceSettings(
        "searx",
        settings,
        scope(server),
        disclosure,
        LIMITS,
        secret=secret,
        private_ca=private_ca,
        resolver=system_resolver,
    )
    return searxng.create(instance)


def lifecycle() -> LifecycleContext:
    return LifecycleContext(provider_id="searx", deadline_monotonic=time.monotonic() + 5, cancellation=_Cancellation())


def context() -> ProviderExecutionContext:
    limits = Limits(*(1_000_000,) * 10, max_redirects=0, max_retries=0)
    return ProviderExecutionContext(
        request_id="r1", operation_id=None, provider_id="searx", deadline_monotonic=time.monotonic() + 5,
        limits=limits, budget_handle=LEDGER.open(OPEN_BUDGET), resource_scope=(), resources=None,  # type: ignore[arg-type]
        cancellation=_Cancellation(), network_scope_id="external_searxng", disclosure_scope_id="search_queries",
    )  # fmt: skip


def search() -> SearchRequest:
    return SearchRequest(query="grenslan test", category="general", max_results=5)


async def searched(searx: SearxngProvider) -> Any:
    started = await searx.initialize(lifecycle())
    try:
        return started, await searx.search(search(), context())
    finally:
        await searx.shutdown(lifecycle())


async def test_an_external_instance_uses_its_private_ca(server: FixtureServer, material: TlsMaterial) -> None:
    pem = material.ca_file.read_text()
    started, outcome = await searched(provider(server, private_ca=lambda: pem))
    assert started.outcome == "completed"
    assert outcome.outcome == "completed", outcome.issues
    assert [item.url for item in outcome.value.items] == ["https://a.test/"]


async def test_without_the_private_ca_the_instance_is_not_trusted(server: FixtureServer) -> None:
    """System trust alone does not accept the instance's private certificate, and no search is answered."""
    _, outcome = await searched(provider(server))
    assert outcome.outcome == "failed"
    assert outcome.issues[0].message == "TLS verification of the SearXNG instance failed"
    assert not any(seen.path == "/searxng/search" for seen in server.routes.seen)


async def test_a_different_ca_does_not_verify_the_instance(server: FixtureServer, tmp_path: Path) -> None:
    other = make_tls_material(_fresh(tmp_path / "other")).ca_file.read_text()
    _, outcome = await searched(provider(server, private_ca=lambda: other))
    assert outcome.outcome == "failed"
    assert outcome.issues[0].message == "TLS verification of the SearXNG instance failed"
    assert server.routes.seen == []


async def test_a_private_ca_without_authority_key_identifier_is_refused(tmp_path: Path) -> None:
    """Strict X.509 verification refuses a certificate that lacks an Authority Key Identifier.

    The private CA is otherwise correct, so the refusal comes only from the
    missing extension. It is reported as a TLS verification failure, not raised.
    """
    lacking = make_tls_material(tmp_path, with_authority_key_identifier=False)
    leaf = x509.load_pem_x509_certificate(lacking.cert_file.read_bytes())
    with pytest.raises(x509.ExtensionNotFound):
        leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    pem = lacking.ca_file.read_text()
    with fixture_server(tls=lacking) as instance:
        instance.routes.responses["/searxng/search"] = (200, [("Content-Type", "application/json")], PAGE.encode())
        instance.routes.responses["/searxng/healthz"] = (200, [], b"OK")
        _, outcome = await searched(provider(instance, private_ca=lambda: pem))
        assert not any(seen.path == "/searxng/search" for seen in instance.routes.seen)
    assert outcome.outcome == "failed"
    assert [issue.code for issue in outcome.issues] == ["network_error"]
    assert outcome.issues[0].message == "TLS verification of the SearXNG instance failed"


async def test_the_credential_is_sent_only_to_the_instance(server: FixtureServer, material: TlsMaterial) -> None:
    """A redirect elsewhere is not followed, so the credential never reaches another origin."""
    pem = material.ca_file.read_text()
    with fixture_server(tls=material) as elsewhere:
        server.routes.responses["/searxng/search"] = (302, [("Location", f"https://localhost:{elsewhere.port}/x")], b"")
        _, outcome = await searched(provider(server, secret=lambda: TOKEN, private_ca=lambda: pem))
        assert elsewhere.routes.seen == []
    assert outcome.outcome == "failed"
    (seen,) = [seen for seen in server.routes.seen if seen.path == "/searxng/search"]
    assert seen.headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in json.dumps([issue.message for issue in outcome.issues])


async def test_health_check_carries_the_credential(server: FixtureServer, material: TlsMaterial) -> None:
    pem = material.ca_file.read_text()
    started, _ = await searched(provider(server, secret=lambda: TOKEN, private_ca=lambda: pem))
    assert started.value.state == "ready"
    (health,) = [seen for seen in server.routes.seen if seen.path == "/searxng/healthz"][:1]
    assert health.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize("which", ["secret", "private_ca"])
async def test_an_unreadable_credential_leaves_the_provider_unavailable(server: FixtureServer, which: str) -> None:
    """Nothing is sent when the credential or CA cannot be read, and the message names the reference only."""

    def unreadable() -> str:
        raise SecretUnavailable("the secret 'searx_token' cannot be read")

    searx = provider(server, secret=unreadable) if which == "secret" else provider(server, private_ca=unreadable)
    started = await searx.initialize(lifecycle())
    await searx.shutdown(lifecycle())
    assert started.outcome == "failed"
    assert started.value is not None
    assert started.value.state == "unavailable"
    assert "'searx_token'" in started.issues[0].message
    assert server.routes.seen == []


@pytest.mark.parametrize(
    ("which", "location"), [("secret", "/credential_ref"), ("private_ca", "/endpoint/private_ca_ref")]
)
def test_credentials_need_an_https_endpoint(server: FixtureServer, which: str, location: str) -> None:
    reader = {which: lambda: "x"}
    with pytest.raises(ConfigurationProblem, match=f"^{location}: .*https"):
        provider(server, scheme="http", secret=reader.get("secret"), private_ca=reader.get("private_ca"))


def test_a_credential_needs_a_disclosure_scope_that_allows_credentials(server: FixtureServer) -> None:
    """A configured credential is refused when the disclosure scope forbids disclosing credentials."""
    forbidding = {**DISCLOSURE, "allow_credentials": False}
    with pytest.raises(ConfigurationProblem, match=r"^/disclosure_scope: must allow credentials"):
        provider(server, secret=lambda: "token", disclosure=forbidding)


def test_a_private_ca_alone_needs_no_credential_disclosure(server: FixtureServer) -> None:
    """Trusting a private CA discloses nothing, so it works under a scope without credentials."""
    provider(server, private_ca=lambda: "x", disclosure={**DISCLOSURE, "allow_credentials": False})


def configured(server: FixtureServer) -> dict[str, Any]:
    data = copy.deepcopy(read_config_data(SAMPLE))
    data["network_scopes"]["external_searxng"] = scope(server)
    data["credential_refs"]["searx_token"] = {
        "secret_ref": "searx_token",
        "network_scope": "external_searxng",
        "purpose": "search",
    }
    data["providers"] = {
        "searxng_external": {
            "family": "search",
            "implementation": "searxng",
            "enabled": True,
            "endpoint": {"url": f"https://localhost:{server.port}/searxng", "private_ca_ref": "searx_ca"},
            "credential_ref": "searx_token",
            "network_scope": "external_searxng",
            "disclosure_scope": "search_queries_with_credentials",
            "limits": {"timeout_ms": 10_000},
            "search": {"deployment": "external", "upstream_engines": ["duckduckgo"]},
            "adapter_settings": {"categories": ["general"], "engine_timeout_ms": 3000},
        }
    }
    data["routing"]["search"] = ["searxng_external"]
    return data


async def test_the_configured_secrets_directory_supplies_both(
    server: FixtureServer, material: TlsMaterial, tmp_path: Path
) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o755)
    secrets.chmod(0o755)
    (secrets / "searx_token").write_text(TOKEN + "\n")
    (secrets / "searx_ca").write_bytes(material.ca_file.read_bytes())
    for name in ("searx_token", "searx_ca"):
        (secrets / name).chmod(0o400)
    registry = builtin_registry()
    providers = await ProviderSet.start(
        validate_provider_config(configured(server), registry.specs()),
        registry,
        SecretStore(secrets),
        resolver=system_resolver,
    )
    try:
        assert providers.state("searxng_external") == "ready"
        outcome = await providers.provider("searxng_external").search(search(), context())
    finally:
        await providers.shutdown()
    assert outcome.outcome == "completed", outcome.issues
    assert server.routes.seen[-1].headers["authorization"] == f"Bearer {TOKEN}"


async def test_without_a_secrets_directory_the_provider_is_unavailable(server: FixtureServer) -> None:
    registry = builtin_registry()
    providers = await ProviderSet.start(
        validate_provider_config(configured(server), registry.specs()), registry, resolver=system_resolver
    )
    try:
        assert providers.state("searxng_external") == "unavailable"
    finally:
        await providers.shutdown()
    assert server.routes.seen == []
