"""The validated form of the service configuration's ``resolver`` section (AD-434).

The service configuration loader builds these from a checked section, so
every value here is already normalized: addresses are canonical IP literals,
domains are lower case without a trailing dot, and plain DNS appears only in
a route to a non-public address. See SERVICE-CONFIGURATION.md for the rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = ["ResolverProtocol", "ResolverRoute", "ResolverServer", "ResolverSettings"]

ResolverProtocol = Literal["plain", "dot", "doh"]


@dataclass(frozen=True, slots=True)
class ResolverServer:
    """One configured resolver, always reached at its IP literal, never looked up."""

    protocol: ResolverProtocol
    address: str
    port: int
    tls_name: str | None = None
    path: str | None = None
    ca_ref: str | None = None

    @property
    def identity(self) -> str:
        """The name or address the server's certificate must show."""
        return self.tls_name if self.tls_name is not None else self.address


@dataclass(frozen=True, slots=True)
class ResolverRoute:
    """Lookups for ``domain`` and its subdomains go to ``server`` and nowhere else."""

    domain: str
    server: ResolverServer


@dataclass(frozen=True, slots=True)
class ResolverSettings:
    timeout_ms: int
    cache_max_entries: int
    cache_max_ttl_seconds: int
    hosts_file: Path | None
    default: ResolverServer | None
    routes: tuple[ResolverRoute, ...]
