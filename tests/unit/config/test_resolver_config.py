"""The ``resolver`` section of the service configuration (SERVICE-CONFIGURATION.md, AD-434)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from grenslan.config.loader import ConfigLoadError
from grenslan.config.provider_config import ConfigValidationError
from grenslan.config.secrets import DEFAULT_SECRETS_DIRECTORY
from grenslan.config.service_config import (
    ServiceConfig,
    load_resolver_section,
    resolver_settings,
    validate_service_config,
)
from grenslan.contracts.registry import ToolRegistry

from service_fixtures import service_data

pytestmark = pytest.mark.gate("I-G02")

TOOLS = frozenset(ToolRegistry.load().tool_names)
DOT_DEFAULT = {"protocol": "dot", "address": "9.9.9.9", "port": 853, "tls_name": "dns.quad9.net"}


def section(**fields: Any) -> dict[str, Any]:
    return {"timeout_ms": 2000, "cache": {"max_entries": 4096, "max_ttl_seconds": 300}, **fields}


def route(**fields: Any) -> dict[str, Any]:
    return {"domain": "corp.example.com", "protocol": "plain", "address": "10.0.0.53", "port": 53, **fields}


def valid(resolver: dict[str, Any]) -> ServiceConfig:
    return validate_service_config(service_data(resolver=resolver), tool_names=TOOLS)


def problems(resolver: dict[str, Any]) -> dict[str, str]:
    with pytest.raises(ConfigValidationError) as excinfo:
        valid(resolver)
    return {problem.location: problem.message for problem in excinfo.value.problems}


def test_absent_section_means_no_resolver_settings() -> None:
    assert resolver_settings(validate_service_config(service_data(), tool_names=TOOLS)) is None


def test_dot_default_and_routes_are_parsed() -> None:
    settings = resolver_settings(
        valid(
            section(
                default=DOT_DEFAULT,
                routes=[
                    route(domain="Corp.Example.COM."),
                    route(domain="searxng", address="127.0.0.11"),
                ],
            )
        )
    )
    assert settings is not None
    assert settings.default is not None
    assert settings.default.identity == "dns.quad9.net"
    assert [r.domain for r in settings.routes] == ["corp.example.com", "searxng"]
    assert settings.routes[0].server.tls_name is None
    assert settings.hosts_file == Path("/etc/hosts")
    assert (settings.timeout_ms, settings.cache_max_entries, settings.cache_max_ttl_seconds) == (2000, 4096, 300)


def test_tls_name_defaults_to_the_address() -> None:
    settings = resolver_settings(valid(section(default={"protocol": "dot", "address": "9.9.9.9", "port": 853})))
    assert settings is not None
    assert settings.default is not None
    assert settings.default.identity == "9.9.9.9"


def test_ipv6_addresses_are_normalized() -> None:
    settings = resolver_settings(valid(section(default={"protocol": "dot", "address": "2620:FE::FE", "port": 853})))
    assert settings is not None
    assert settings.default is not None
    assert settings.default.address == "2620:fe::fe"


def test_hosts_file_null_turns_the_step_off() -> None:
    settings = resolver_settings(valid(section(hosts_file=None)))
    assert settings is not None
    assert settings.hosts_file is None
    assert settings.default is None
    assert settings.routes == ()


def test_doh_route_with_path_and_ca() -> None:
    settings = resolver_settings(
        valid(
            section(
                routes=[route(protocol="doh", port=443, path="/dns-query", tls_name="dns.lab", ca_ref="lab-ca.pem")]
            )
        )
    )
    assert settings is not None
    server = settings.routes[0].server
    assert (server.protocol, server.path, server.ca_ref, server.identity) == (
        "doh",
        "/dns-query",
        "lab-ca.pem",
        "dns.lab",
    )


@pytest.mark.parametrize(
    ("resolver", "location"),
    [
        (section(default={"protocol": "plain", "address": "10.0.0.53", "port": 53}), "/resolver/default/protocol"),
        (section(routes=[route(address="9.9.9.9")]), "/resolver/routes/0/address"),
        (section(routes=[route(address="dns.corp.example.com")]), "/resolver/routes/0/address"),
        (section(routes=[route(address="fe80::1%eth0")]), "/resolver/routes/0/address"),
        (section(routes=[route(tls_name="dns.corp")]), "/resolver/routes/0/tls_name"),
        (section(routes=[route(ca_ref="corp-ca.pem")]), "/resolver/routes/0/ca_ref"),
        (section(routes=[route(protocol="doh", port=443)]), "/resolver/routes/0/path"),
        (section(routes=[route(protocol="doh", port=443, path="dns-query")]), "/resolver/routes/0/path"),
        (section(routes=[route(protocol="doh", port=443, path="/q?x=1")]), "/resolver/routes/0/path"),
        (section(routes=[route(protocol="dot", port=853, path="/dns-query")]), "/resolver/routes/0/path"),
        (section(routes=[route(domain="*.corp.example.com")]), "/resolver/routes/0/domain"),
        (section(routes=[route(domain="10.0.0.1")]), "/resolver/routes/0/domain"),
        (section(routes=[route(domain=".")]), "/resolver/routes/0/domain"),
        (section(routes=[route(), route(domain="CORP.example.com.")]), "/resolver/routes/1/domain"),
        (
            section(default={"protocol": "dot", "address": "9.9.9.9", "port": 853, "tls_name": "bad name"}),
            "/resolver/default/tls_name",
        ),
    ],
)
def test_invalid_sections_are_refused_with_their_location(resolver: dict[str, Any], location: str) -> None:
    assert location in problems(resolver)


@pytest.mark.parametrize("missing", ["timeout_ms", "cache"])
def test_missing_limits_are_refused(missing: str) -> None:
    resolver = section()
    del resolver[missing]
    assert problems(resolver)


def test_missing_cache_limit_is_refused() -> None:
    resolver = section()
    del resolver["cache"]["max_ttl_seconds"]
    assert problems(resolver)


def test_load_resolver_section_without_a_file_is_unconfigured(tmp_path: Path) -> None:
    settings, store = load_resolver_section(tmp_path / "absent.yaml", {})
    assert settings is None
    assert store.directory == DEFAULT_SECRETS_DIRECTORY


def test_load_resolver_section_checks_only_resolver_and_secrets(tmp_path: Path) -> None:
    path = tmp_path / "service.yaml"
    path.write_text(
        yaml.safe_dump({"resolver": section(default=DOT_DEFAULT), "secrets": {"directory": str(tmp_path)}}),
        encoding="utf-8",
    )
    settings, store = load_resolver_section(path, {})
    assert settings is not None
    assert settings.default is not None
    assert settings.default.address == "9.9.9.9"
    assert store.directory == tmp_path

    path.write_text(yaml.safe_dump({"resolver": section(routes=[route(address="9.9.9.9")])}), encoding="utf-8")
    with pytest.raises(ConfigLoadError) as excinfo:
        load_resolver_section(path, {})
    assert [problem.location for problem in excinfo.value.problems] == ["/resolver/routes/0/address"]


def test_load_resolver_section_without_a_resolver_section_is_unconfigured(tmp_path: Path) -> None:
    path = tmp_path / "service.yaml"
    path.write_text(yaml.safe_dump(service_data()), encoding="utf-8")
    settings, _ = load_resolver_section(path, {})
    assert settings is None


def test_load_resolver_section_refuses_an_unreadable_file(tmp_path: Path) -> None:
    path = tmp_path / "service.yaml"
    path.write_text(yaml.safe_dump({"resolver": section()}), encoding="utf-8")
    path.chmod(0)
    try:
        with pytest.raises(ConfigLoadError):
            load_resolver_section(path, {})
    finally:
        path.chmod(0o600)
