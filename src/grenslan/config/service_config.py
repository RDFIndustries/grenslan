"""Service configuration: TLS, ingress, consumer credentials, OAuth issuers and profiles.

Specified by ``docs/implementation/SERVICE-CONFIGURATION.md``. Validation has
the same two stages as the provider configuration: the packaged JSON Schema
(``SERVICE_CONFIG_SCHEMA.json``) checks structure and closed objects; if it
passes, the cross-field checks follow and all of their problems are reported
together. Problem messages name a location but never the configured value.

A short allowlist of settings can be overridden by ``GRENSLAN_*`` environment
variables. Any other ``GRENSLAN_*`` variable is an error, so a misspelt
override cannot be silently ignored. Credentials, issuers and profiles are
never overridable: they are security policy and belong in the reviewed file.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from grenslan.client._core import CLIENT_VARIABLES
from grenslan.config.loader import DEFAULT_MAX_CONFIG_BYTES, ConfigLoadError, LoadProblem, read_config_data
from grenslan.config.provider_config import (
    ConfigProblem,
    ConfigValidationError,
    freeze_config,
    schema_problems,
)
from grenslan.config.secrets import DEFAULT_SECRETS_DIRECTORY, SecretStore
from grenslan.network.addresses import address_permitted
from grenslan.network.resolver_settings import ResolverRoute, ResolverServer, ResolverSettings
from grenslan.service.profiles import PERMISSION_NAMES, PROFILES

PACKAGED_SCHEMA = Path(__file__).with_name("SERVICE_CONFIG_SCHEMA.json")

SERVICE_CONFIG_VARIABLE = "GRENSLAN_SERVICE_CONFIG"
PROVIDER_CONFIG_VARIABLE = "GRENSLAN_PROVIDER_CONFIG"
BACKUP_PASSPHRASE_VARIABLE = "GRENSLAN_BACKUP_PASSPHRASE"  # noqa: S105 - a variable name, not a passphrase
_PATH_VARIABLES = frozenset({SERVICE_CONFIG_VARIABLE, PROVIDER_CONFIG_VARIABLE, BACKUP_PASSPHRASE_VARIABLE})
"""Variables that are not settings: the two file paths, and the passphrase of ``grenslan config``."""
_OVERRIDES: Mapping[str, tuple[tuple[str, str], str]] = {
    "GRENSLAN_LISTEN_HOST": (("listen", "host"), "string"),
    "GRENSLAN_LISTEN_PORT": (("listen", "port"), "integer"),
    "GRENSLAN_TLS_CERTIFICATE_FILE": (("tls", "certificate_file"), "string"),
    "GRENSLAN_TLS_PRIVATE_KEY_FILE": (("tls", "private_key_file"), "string"),
    "GRENSLAN_ALLOWED_HOSTS": (("ingress", "allowed_hosts"), "list"),
    "GRENSLAN_ALLOWED_ORIGINS": (("ingress", "allowed_origins"), "list"),
    "GRENSLAN_MAX_REQUEST_BYTES": (("ingress", "max_request_bytes"), "integer"),
    "GRENSLAN_TOOLS_PROFILE": (("tools", "profile"), "string"),
    "GRENSLAN_SECRETS_DIRECTORY": (("secrets", "directory"), "string"),
    # An empty key names a top-level setting.
    "GRENSLAN_TRACKER_RULES_FILE": (("tracker_rules_file", ""), "string"),
}
_DECIMAL = re.compile(r"^[0-9]{1,10}$")
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_DEFAULT_HOSTS_FILE = "/etc/hosts"


@dataclass(frozen=True, slots=True)
class ServiceConfig:
    """Validated, immutable service configuration. Host names and origins are lower case."""

    data: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ExecutionSettings:
    """Admission, operation and shutdown limits from the ``execution`` section (EXECUTION-DESIGN.md E8).

    The running-work cap across all applications is not here: it is the
    provider configuration's ``limits.max_concurrency``, the value capability
    discovery publishes.
    """

    max_concurrent_per_application: int
    max_waiting: int
    max_wait_ms: int
    max_operations: int
    max_operations_per_application: int
    max_retained_bytes: int
    operation_lifetime_ms: int
    cancel_grace_ms: int
    shutdown_grace_ms: int
    reserved_light: int | None = None
    """Running slots kept for light work (AD-410); None for the default, :meth:`light_reserve`."""

    @classmethod
    def from_config(cls, service: ServiceConfig) -> ExecutionSettings:
        return cls(**{name: int(value) for name, value in service.data["execution"].items()})

    def light_reserve(self, max_concurrency: int) -> int:
        """The slots of ``max_concurrency`` kept for light work: as configured, or a quarter of them, at least one,
        while at least one slot is left for heavy work."""
        if self.reserved_light is not None:
            return self.reserved_light
        return min(max(1, max_concurrency // 4), max_concurrency - 1)


def execution_problems(settings: ExecutionSettings, *, provider_limits: Mapping[str, Any]) -> list[ConfigProblem]:
    """Checks that need the provider configuration as well as the service configuration."""
    found: list[ConfigProblem] = []
    limit = int(provider_limits["max_concurrency"])
    if settings.max_concurrent_per_application > limit:
        found.append(
            ConfigProblem(
                "/execution/max_concurrent_per_application",
                f"must not exceed the provider configuration's limits.max_concurrency ({limit})",
            )
        )
    if settings.reserved_light is not None and settings.reserved_light >= limit:
        found.append(
            ConfigProblem(
                "/execution/reserved_light",
                f"must be below the provider configuration's limits.max_concurrency ({limit})",
            )
        )
    output = int(provider_limits["max_output_bytes"])
    if settings.max_retained_bytes < output:
        # Otherwise an operation asking for the operator's full output allowance could never be accepted.
        found.append(
            ConfigProblem(
                "/execution/max_retained_bytes",
                f"must be at least the provider configuration's limits.max_output_bytes ({output})",
            )
        )
    longest = int(provider_limits["timeout_ms"]) + 2 * settings.cancel_grace_ms
    if settings.operation_lifetime_ms < longest:
        # An operation runs at most its timeout plus the signal and hard-stop graces; it must not expire first.
        found.append(
            ConfigProblem(
                "/execution/operation_lifetime_ms",
                f"must be at least limits.timeout_ms plus twice cancel_grace_ms ({longest})",
            )
        )
    return found


@cache
def _schema_validator() -> Draft202012Validator:
    schema = json.loads(PACKAGED_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _parse_override(kind: str, raw: str) -> Any:
    if kind == "integer":
        if not _DECIMAL.fullmatch(raw):
            raise ValueError("must be a decimal integer")
        return int(raw)
    if kind == "list":
        if raw == "":
            return []
        items = [item.strip() for item in raw.split(",")]
        if any(not item for item in items):
            raise ValueError("must be a comma-separated list without empty items")
        return items
    return raw


def apply_environment(
    data: Mapping[str, Any], environ: Mapping[str, str]
) -> tuple[dict[str, Any], list[ConfigProblem]]:
    """Return a copy of ``data`` with the permitted overrides applied, and the problems found."""
    result = copy.deepcopy(dict(data))
    problems: list[ConfigProblem] = []
    for variable in sorted(environ):
        if not variable.startswith("GRENSLAN_") or variable in _PATH_VARIABLES or variable in CLIENT_VARIABLES:
            continue
        override = _OVERRIDES.get(variable)
        if override is None:
            problems.append(ConfigProblem(variable, "not a recognized Grenslan setting"))
            continue
        (section, key), kind = override
        try:
            value = _parse_override(kind, environ[variable])
        except ValueError as exc:
            problems.append(ConfigProblem(variable, str(exc)))
            continue
        if not key:
            result[section] = value
            continue
        target = result.setdefault(section, {})
        if isinstance(target, dict):
            target[key] = value
    return result, problems


def is_host(value: str) -> bool:
    """True for an IP address or a host name (lower case, without a port)."""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        return True
    labels = value.split(".")
    return len(value) <= 253 and all(_LABEL.fullmatch(label) for label in labels) and not labels[-1].isdigit()


class _Checker:
    def __init__(self, data: dict[str, Any], tool_names: Collection[str]) -> None:
        self.data = data
        self.tools = tool_names
        self.problems: list[ConfigProblem] = []

    def problem(self, location: str, message: str) -> None:
        self.problems.append(ConfigProblem(location, message))

    def run(self) -> list[ConfigProblem]:
        if not is_host(self.data["listen"]["host"].lower()):
            self.problem("/listen/host", "must be an IP address or host name")
        ingress = self.data["ingress"]
        ingress["allowed_hosts"] = [
            self.host(f"/ingress/allowed_hosts/{i}", h) for i, h in enumerate(ingress["allowed_hosts"])
        ]
        ingress["allowed_origins"] = [
            self.origin(f"/ingress/allowed_origins/{i}", origin) for i, origin in enumerate(ingress["allowed_origins"])
        ]
        profiles = self.profiles()
        if self.data["tools"]["profile"] not in profiles:
            self.problem("/tools/profile", "unknown profile")
        digests: set[str] = set()
        for credential_id, credential in self.data["credentials"].items():
            base = f"/credentials/{credential_id}"
            self.tool_list(f"{base}/permissions", credential["permissions"])
            if credential["token_sha256"] in digests:
                self.problem(f"{base}/token_sha256", "token digest is already used by another credential")
            digests.add(credential["token_sha256"])
            if "profile" in credential and credential["profile"] not in profiles:
                self.problem(f"{base}/profile", "unknown profile")
        if "oauth" in self.data:
            self.oauth(self.data["oauth"], set(ingress["allowed_hosts"]))
        execution = self.data["execution"]
        if execution["max_operations_per_application"] > execution["max_operations"]:
            self.problem("/execution/max_operations_per_application", "must not exceed max_operations")
        if execution["shutdown_grace_ms"] < execution["cancel_grace_ms"]:
            # A shorter drain would close connections before stopped work could answer.
            self.problem("/execution/shutdown_grace_ms", "must be at least cancel_grace_ms")
        if "resolver" in self.data:
            self.resolver(self.data["resolver"])
        return self.problems

    def resolver(self, resolver: dict[str, Any]) -> None:
        resolver.setdefault("hosts_file", _DEFAULT_HOSTS_FILE)
        if "default" in resolver:
            self.resolver_server("/resolver/default", resolver["default"], routed=False)
        seen: set[str] = set()
        for index, route in enumerate(resolver.get("routes", [])):
            base = f"/resolver/routes/{index}"
            self.resolver_server(base, route, routed=True)
            domain = route["domain"].lower()
            domain = domain[:-1] if domain.endswith(".") else domain
            try:
                ipaddress.ip_address(domain)
            except ValueError:
                literal = False
            else:
                literal = True
            if literal or not domain or not is_host(domain):
                self.problem(f"{base}/domain", "must be a domain name of whole labels, without wildcards")
            elif domain in seen:
                self.problem(f"{base}/domain", "domain already has a route")
            seen.add(domain)
            route["domain"] = domain

    def resolver_server(self, base: str, server: dict[str, Any], *, routed: bool) -> None:
        protocol = server["protocol"]
        try:
            if "%" in server["address"]:
                raise ValueError("zone-scoped address")
            address = ipaddress.ip_address(server["address"])
        except ValueError:
            # A host name would need a lookup before the resolver exists; zone-scoped addresses are refused too.
            self.problem(f"{base}/address", "must be an IP address; resolver servers are never looked up")
            address = None
        if address is not None:
            server["address"] = str(address)
        if protocol == "plain":
            if not routed:
                self.problem(f"{base}/protocol", "the default resolver must use dot or doh")
            elif address is not None and address_permitted(address):
                self.problem(f"{base}/address", "plain DNS is permitted only to a non-public resolver address")
            for name in ("tls_name", "ca_ref"):
                if name in server:
                    self.problem(f"{base}/{name}", "applies only to dot and doh")
        elif "tls_name" in server:
            server["tls_name"] = self.host(f"{base}/tls_name", server["tls_name"])
        if protocol == "doh":
            path = server.get("path")
            if path is None:
                self.problem(f"{base}/path", "is required for doh")
            elif not path.startswith("/") or "?" in path or "#" in path:
                self.problem(f"{base}/path", "must be an absolute path without query or fragment")
        elif "path" in server:
            self.problem(f"{base}/path", "applies only to doh")

    def host(self, location: str, value: str) -> str:
        normalized = value.lower()
        if not is_host(normalized):
            self.problem(location, "must be a host name or IP address without a port")
        return normalized

    def origin(self, location: str, value: str) -> str:
        normalized = value.lower()
        try:
            parts = urlsplit(normalized)
            port = parts.port
        except ValueError:
            self.problem(location, "must be an origin of the form scheme://host[:port]")
            return normalized
        if (
            parts.scheme not in _DEFAULT_PORTS
            or not parts.hostname
            or "@" in parts.netloc
            or parts.path
            or parts.query
            or parts.fragment
            or normalized.endswith(("?", "#"))
            or not is_host(parts.hostname)
        ):
            self.problem(location, "must be an origin of the form scheme://host[:port] with scheme https or http")
        elif port == _DEFAULT_PORTS[parts.scheme]:
            self.problem(location, "must omit the default port, as browsers do")
        return normalized

    def tool_list(self, location: str, tools: list[str]) -> None:
        for index, tool in enumerate(tools):
            if tool not in self.tools and tool not in PERMISSION_NAMES:
                self.problem(f"{location}/{index}", "not a registered tool")

    def profiles(self) -> set[str]:
        custom = self.data["tools"].get("custom_profiles", {})
        for name, tools in custom.items():
            base = f"/tools/custom_profiles/{name}"
            if name in PROFILES or name == "custom":
                self.problem(base, "a custom profile cannot reuse a built-in profile name")
            for index, tool in enumerate(tools):
                if tool not in PROFILES["full"]:
                    self.problem(f"{base}/{index}", "not a tool that a profile can expose")
        return set(PROFILES) | set(custom)

    def https_url(self, location: str, value: str) -> str | None:
        try:
            parts = urlsplit(value)
            parts.port  # noqa: B018 - raises for an invalid port
        except ValueError:
            parts = None
        if parts is None or parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
            self.problem(location, "must be an https URL with a host")
            return None
        if parts.query or parts.fragment or "?" in value or "#" in value:
            self.problem(location, "must not have a query or fragment")
            return None
        return parts.hostname

    def oauth(self, oauth: Mapping[str, Any], allowed_hosts: set[str]) -> None:
        host = self.https_url("/oauth/resource", oauth["resource"])
        if host is not None and host not in allowed_hosts:
            self.problem("/oauth/resource", "the resource host must be in ingress.allowed_hosts")
        seen: set[str] = set()
        for issuer_id, issuer in oauth["issuers"].items():
            base = f"/oauth/issuers/{issuer_id}"
            self.https_url(f"{base}/issuer", issuer["issuer"])
            if issuer["issuer"] in seen:
                self.problem(f"{base}/issuer", "issuer is already configured")
            seen.add(issuer["issuer"])
            for scope, tools in issuer["scopes"].items():
                self.tool_list(f"{base}/scopes/{scope}", tools)


def validate_service_config(data: Mapping[str, Any], *, tool_names: Collection[str]) -> ServiceConfig:
    """Validate configuration data or raise :class:`ConfigValidationError` listing every problem."""
    problems = schema_problems(_schema_validator(), data)
    checked = copy.deepcopy(dict(data))
    if not problems:
        problems = _Checker(checked, tool_names).run()
    if problems:
        raise ConfigValidationError(problems)
    return ServiceConfig(freeze_config(checked))


def load_service_config_file(
    path: Path,
    environ: Mapping[str, str],
    *,
    tool_names: Collection[str],
    max_bytes: int = DEFAULT_MAX_CONFIG_BYTES,
) -> ServiceConfig:
    """Read ``path``, apply environment overrides and validate; every failure is a :class:`ConfigLoadError`."""
    data, environment_problems = apply_environment(read_config_data(path, max_bytes=max_bytes), environ)
    problems = [LoadProblem(p.location, p.message) for p in environment_problems]
    try:
        config = validate_service_config(data, tool_names=tool_names)
    except ConfigValidationError as exc:
        problems += [LoadProblem(p.location, p.message) for p in exc.problems]
    if problems:
        raise ConfigLoadError(problems)
    return config


def _resolver_server(server: Mapping[str, Any]) -> ResolverServer:
    return ResolverServer(
        protocol=server["protocol"],
        address=server["address"],
        port=server["port"],
        tls_name=server.get("tls_name"),
        path=server.get("path"),
        ca_ref=server.get("ca_ref"),
    )


def resolver_settings(config: ServiceConfig) -> ResolverSettings | None:
    """The configured resolver, or ``None`` when the section is absent and the system resolver applies."""
    section = config.data.get("resolver")
    if section is None:
        return None
    default = section.get("default")
    hosts_file = section["hosts_file"]
    return ResolverSettings(
        timeout_ms=section["timeout_ms"],
        cache_max_entries=section["cache"]["max_entries"],
        cache_max_ttl_seconds=section["cache"]["max_ttl_seconds"],
        hosts_file=None if hosts_file is None else Path(hosts_file),
        default=None if default is None else _resolver_server(default),
        routes=tuple(ResolverRoute(r["domain"], _resolver_server(r)) for r in section.get("routes", ())),
    )


@cache
def _resolver_section_validator() -> Draft202012Validator:
    full = json.loads(PACKAGED_SCHEMA.read_text(encoding="utf-8"))
    schema = {
        "$schema": full["$schema"],
        "type": "object",
        "properties": {name: full["properties"][name] for name in ("resolver", "secrets")},
        "$defs": full["$defs"],
    }
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def load_resolver_section(path: Path, environ: Mapping[str, str]) -> tuple[ResolverSettings | None, SecretStore]:
    """The resolver and secret store from the service file at ``path``, checking only those two sections.

    For outbound commands that run without a full service configuration. A
    missing file means no resolver configuration, so the system resolver
    applies; an unreadable file or an invalid section is a ConfigLoadError.
    """
    if not path.exists():
        return None, SecretStore(DEFAULT_SECRETS_DIRECTORY)
    data, environment_problems = apply_environment(read_config_data(path), environ)
    sections: dict[str, Any] = {name: data[name] for name in ("resolver", "secrets") if name in data}
    problems = environment_problems + schema_problems(_resolver_section_validator(), sections)
    if not problems and "resolver" in sections:
        checker = _Checker(sections, ())
        checker.resolver(sections["resolver"])
        problems = checker.problems
    if problems:
        raise ConfigLoadError([LoadProblem(p.location, p.message) for p in problems])
    config = ServiceConfig(freeze_config(sections))
    return resolver_settings(config), secret_store(config)


def secret_store(config: ServiceConfig) -> SecretStore:
    """The provider secret store: ``secrets.directory``, or ``/run/secrets`` when the section is absent."""
    section = config.data.get("secrets")
    return SecretStore(Path(section["directory"]) if section is not None else DEFAULT_SECRETS_DIRECTORY)
