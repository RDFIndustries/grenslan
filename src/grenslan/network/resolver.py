"""The service-wide resolver (AD-434).

Without a ``resolver`` section in the service configuration, every outbound
name is resolved by the host's system resolver. With one, a
``ServiceResolver`` answers instead:

1. A name in the configured hosts file is answered from it, and no resolver
   is asked.
2. Otherwise the name goes to the route whose domain is the longest whole-label
   suffix of it, else to the default resolver, else (when no default is
   configured) to the system resolver as an absolute name, so the host's
   search list cannot expand it into a routed name.
3. An alias chain inside one response is followed only while it stays in the
   queried name's route. A name in another route is looked up afresh through
   that route, so an internal name's addresses only ever come from its own
   resolver.

There is no fallback. When the chosen resolver cannot answer, the lookup is
unresolved, and the name is never sent anywhere else. Answers grant no
access: ``PolicyBackend`` checks every address when it connects.

Diagnostics record the route, the protocol and the outcome of each lookup,
never the name or its answers.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import ssl
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Protocol

import anyio
import dns.exception
import dns.message
import dns.name
import dns.rcode
import dns.rdataclass
import dns.rdatatype
import httpcore2

from grenslan.config.secrets import SecretStore
from grenslan.network.backend import Resolver, system_resolver
from grenslan.network.dns_transports import transport_for
from grenslan.network.errors import OutboundError
from grenslan.network.resolver_settings import ResolverSettings

__all__ = [
    "MAX_CNAME_STEPS",
    "MAX_HOSTS_BYTES",
    "ServiceResolver",
    "Transport",
    "build_resolver",
    "parse_hosts",
    "read_resolver_cas",
]

MAX_CNAME_STEPS = 8
MAX_HOSTS_BYTES = 1_048_576

_LOGGER = logging.getLogger("grenslan.resolver")
_QUERY_TYPES = (dns.rdatatype.A, dns.rdatatype.AAAA)
_ACCEPTED_RCODES = (dns.rcode.NOERROR, dns.rcode.NXDOMAIN)


class Transport(Protocol):
    """One configured resolver server: sends a DNS query in wire format and returns the reply."""

    async def exchange(self, wire: bytes) -> bytes: ...

    async def aclose(self) -> None: ...


class _Failed(Exception):
    """A lookup step through ``route`` failed; ``category`` is connect, tls, timeout or protocol."""

    def __init__(self, route: str, category: str) -> None:
        super().__init__(category)
        self.route = route
        self.category = category


def _category(error: BaseException) -> str:
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    # A failed TLS upgrade reaches here as a connection error; the certificate failure underneath is what matters.
    if any(isinstance(candidate, ssl.SSLError) for candidate in chain):
        return "tls"
    for candidate in chain:
        if isinstance(candidate, OutboundError):
            return candidate.kind if candidate.kind in ("connect", "timeout") else "protocol"
    if isinstance(error, (TimeoutError, httpcore2.TimeoutException, dns.exception.Timeout)):
        return "timeout"
    if isinstance(error, (httpcore2.ConnectError, OSError, EOFError, anyio.EndOfStream, anyio.BrokenResourceError)):
        return "connect"
    return "protocol"


HOSTS_ROUTE = "(hosts)"
DEFAULT_ROUTE = "(default)"
SYSTEM_ROUTE = "(system)"
INVALID_ROUTE = "(invalid)"
"""Labels for the hosts step, the default, the system resolver and a name that is not a DNS name.

``route_for`` gives the first three; no configured domain can equal any of them.
"""


def canonical_name(name: str) -> str:
    """``name`` as it is queried: lower case, without the final dot. Raises ``ValueError`` if it is not a DNS name.

    The text is taken from the parsed name, so routing, the hosts step and the
    cache key always agree with the query, whatever separators, escapes or
    trailing dot the caller used.
    """
    try:
        parsed = dns.name.from_text(name)
    except (dns.exception.DNSException, UnicodeError):
        raise ValueError("the name is not a valid DNS name") from None
    if len(parsed.labels) == 0 or parsed == dns.name.root:
        raise ValueError("the name is not a valid DNS name")
    return parsed.to_text(omit_final_dot=True).lower()


def _canonical_or_none(name: str) -> str | None:
    try:
        return canonical_name(name)
    except ValueError:
        return None


def parse_hosts(text: str) -> dict[str, list[str]]:
    """Names to addresses from hosts-file text. Malformed and zone-scoped entries are skipped."""
    hosts: dict[str, list[str]] = {}
    for line in text.splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) < 2:  # an address and at least one name
            continue
        if "%" in fields[0]:
            continue
        try:
            address = str(ipaddress.ip_address(fields[0]))
        except ValueError:
            continue
        for name in fields[1:]:
            canonical = _canonical_or_none(name)
            if canonical is None:
                continue
            addresses = hosts.setdefault(canonical, [])
            if address not in addresses:
                addresses.append(address)
    return hosts


class ServiceResolver:
    """A ``Resolver`` that applies the configured hosts file, routes, default and cache."""

    def __init__(
        self,
        settings: ResolverSettings,
        *,
        default: Transport | None,
        routes: Sequence[tuple[str, Transport]],
        hosts: Mapping[str, list[str]],
        system: Resolver,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._default = default
        self._routes = sorted(
            ((canonical_name(domain), transport) for domain, transport in routes), key=lambda r: -len(r[0])
        )
        self._protocols = {canonical_name(route.domain): route.server.protocol for route in settings.routes}
        self._hosts = {
            canonical: list(addresses)
            for name, addresses in hosts.items()
            if (canonical := _canonical_or_none(name)) is not None
        }
        self._system = system
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, list[str]]] = OrderedDict()

    def route_for(self, name: str) -> str:
        """``HOSTS_ROUTE``, the matching route's domain, ``DEFAULT_ROUTE`` or ``SYSTEM_ROUTE``.

        ``name`` is canonical (``canonical_name``).
        """
        if name in self._hosts:
            return HOSTS_ROUTE
        for domain, _ in self._routes:
            if name == domain or name.endswith("." + domain):
                return domain
        return DEFAULT_ROUTE if self._default is not None else SYSTEM_ROUTE

    def _transport(self, route: str) -> Transport | None:
        if route == DEFAULT_ROUTE:
            return self._default
        for domain, transport in self._routes:
            if domain == route:
                return transport
        return None

    def _protocol(self, route: str) -> str:
        if route == DEFAULT_ROUTE:
            return self._settings.default.protocol if self._settings.default is not None else "system"
        if route == HOSTS_ROUTE:
            return "hosts"
        if route == SYSTEM_ROUTE:
            return "system"
        if route == INVALID_ROUTE:
            return "none"
        return self._protocols[route]

    async def __call__(self, host: str, port: int) -> list[str]:
        started = time.monotonic()
        steps = 0
        try:
            name = canonical_name(host)
        except ValueError as error:
            self._log(INVALID_ROUTE, "invalid", 0, cached=False, started=started)
            raise OutboundError("unresolved", str(error)) from None
        route = self.route_for(name)
        cached = self._cached(name)
        if cached is not None:
            self._log(route, "answered", 0, cached=True, started=started)
            return cached
        try:
            with anyio.fail_after(self._settings.timeout_ms / 1000):
                addresses, ttl, steps = await self._resolve(name, port)
        except _Failed as failure:
            self._log(failure.route, failure.category, steps, cached=False, started=started)
            raise self._unresolved(failure.route, failure.category) from None
        except TimeoutError:
            self._log(route, "timeout", steps, cached=False, started=started)
            raise self._unresolved(route, "timeout") from None
        if addresses and ttl is not None:
            self._store(name, addresses, ttl)
        self._log(route, "answered" if addresses else "empty", steps, cached=False, started=started)
        return addresses

    @staticmethod
    def _unresolved(route: str, category: str) -> OutboundError:
        if route == DEFAULT_ROUTE:
            return OutboundError("unresolved", f"the default resolver failed: {category}")
        return OutboundError("unresolved", f"the resolver for route {route} failed: {category}")

    async def _resolve(self, name: str, port: int) -> tuple[list[str], int | None, int]:
        """Addresses for ``name``, the smallest TTL seen (None if not cacheable) and the steps taken."""
        seen: set[str] = set()
        ttl: int | None = None
        step_name = name
        route = self.route_for(name)
        for step in range(MAX_CNAME_STEPS + 1):
            if step_name in seen:
                raise _Failed(route, "protocol")
            seen.add(step_name)
            route = self.route_for(step_name)
            if route == HOSTS_ROUTE:
                return list(self._hosts[step_name]), None, step + 1
            if route == SYSTEM_ROUTE:
                return await self._system(step_name + ".", port), None, step + 1
            transport = self._transport(route)
            assert transport is not None  # noqa: S101 - route_for only names configured routes
            addresses, step_ttl, next_name = await self._step(route, transport, step_name)
            if step_ttl is not None:
                ttl = step_ttl if ttl is None else min(ttl, step_ttl)
            if addresses or next_name is None:
                return addresses, ttl, step + 1
            step_name = next_name
        raise _Failed(route, "protocol")

    async def _step(self, route: str, transport: Transport, name: str) -> tuple[list[str], int | None, str | None]:
        addresses: list[str] = []
        ttl: int | None = None
        next_name: str | None = None
        for rdtype in _QUERY_TYPES:
            query = dns.message.make_query(name, rdtype)
            try:
                reply = await transport.exchange(query.to_wire())
            except Exception as error:  # noqa: BLE001 - every transport failure fails the lookup closed
                raise _Failed(route, _category(error)) from None
            try:
                response = dns.message.from_wire(reply)
            except Exception:  # noqa: BLE001 - an unparseable reply is untrusted input, not a crash
                raise _Failed(route, "protocol") from None
            if not query.is_response(response) or response.rcode() not in _ACCEPTED_RCODES:
                raise _Failed(route, "protocol")
            found, found_ttl, target = self._chain(route, response, name, rdtype)
            addresses.extend(address for address in found if address not in addresses)
            if found_ttl is not None:
                ttl = found_ttl if ttl is None else min(ttl, found_ttl)
            next_name = next_name or target
        return addresses, ttl, next_name

    def _chain(
        self, route: str, response: dns.message.Message, name: str, rdtype: dns.rdatatype.RdataType
    ) -> tuple[list[str], int | None, str | None]:
        """Follow the alias chain from ``name`` while it stays in ``route``: addresses, TTL and the next name.

        The next name is the alias target to look up as a new step: one in another
        route, or one the response names without giving its addresses.
        """
        owner = dns.name.from_text(name)
        ttl: int | None = None
        target_name: str | None = None
        for _ in range(MAX_CNAME_STEPS + 1):
            addresses = response.get_rrset(response.answer, owner, dns.rdataclass.IN, rdtype)
            if addresses is not None:
                ttl = addresses.ttl if ttl is None else min(ttl, addresses.ttl)
                return [rdata.to_text() for rdata in addresses], ttl, None
            alias = response.get_rrset(response.answer, owner, dns.rdataclass.IN, dns.rdatatype.CNAME)
            if alias is None:
                return [], ttl, target_name
            ttl = alias.ttl if ttl is None else min(ttl, alias.ttl)
            target = alias[0].target
            target_name = canonical_name(target.to_text())
            if self.route_for(target_name) != route:
                return [], ttl, target_name
            owner = target
        return [], ttl, None

    def _cached(self, name: str) -> list[str] | None:
        entry = self._cache.get(name)
        if entry is None:
            return None
        expiry, addresses = entry
        if self._clock() >= expiry:
            del self._cache[name]
            return None
        self._cache.move_to_end(name)
        return list(addresses)

    def _store(self, name: str, addresses: list[str], ttl: int) -> None:
        limit = self._settings.cache_max_entries
        if limit == 0:
            return
        self._cache[name] = (self._clock() + min(ttl, self._settings.cache_max_ttl_seconds), list(addresses))
        self._cache.move_to_end(name)
        while len(self._cache) > limit:
            self._cache.popitem(last=False)

    def _log(self, route: str, outcome: str, steps: int, *, cached: bool, started: float) -> None:
        failed = outcome not in ("answered", "empty")
        _LOGGER.log(
            logging.WARNING if failed else logging.DEBUG,
            "lookup via %s (%s): %s",
            route,
            self._protocol(route),
            outcome,
            extra={
                "resolver_route": route,
                "resolver_protocol": self._protocol(route),
                "resolver_outcome": outcome,
                "resolver_steps": steps,
                "resolver_cached": cached,
                "resolver_duration_ms": round((time.monotonic() - started) * 1000, 2),
            },
        )

    async def aclose(self) -> None:
        transports = ([self._default] if self._default is not None else []) + [t for _, t in self._routes]
        for transport in transports:
            await transport.aclose()


def read_resolver_cas(settings: ResolverSettings, secrets: SecretStore) -> dict[str, str]:
    """Each configured ``ca_ref`` and its checked PEM bundle; raises ``SecretUnavailable``."""
    servers = ([settings.default] if settings.default is not None else []) + [r.server for r in settings.routes]
    return {s.ca_ref: secrets.ca_bundle(s.ca_ref) for s in servers if s.ca_ref is not None}


def read_hosts(path: Path | None) -> dict[str, list[str]]:
    """The hosts file's entries; a missing file has none. Raises ``ValueError`` naming the setting only."""
    if path is None:
        return {}
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_HOSTS_BYTES + 1)
    except FileNotFoundError:
        return {}
    except OSError:
        raise ValueError("resolver.hosts_file cannot be read") from None
    if len(raw) > MAX_HOSTS_BYTES:
        raise ValueError(f"resolver.hosts_file exceeds {MAX_HOSTS_BYTES} bytes")
    return parse_hosts(raw.decode("utf-8", errors="replace"))


def build_resolver(settings: ResolverSettings | None, secrets: SecretStore) -> AbstractAsyncContextManager[Resolver]:
    """The service resolver while the context is open: ``system_resolver`` when nothing is configured."""
    return _opened(settings, secrets)


@contextlib.asynccontextmanager
async def _opened(settings: ResolverSettings | None, secrets: SecretStore) -> AsyncIterator[Resolver]:
    if settings is None:
        yield system_resolver
        return
    cas = read_resolver_cas(settings, secrets)
    hosts = read_hosts(settings.hosts_file)
    timeout = settings.timeout_ms / 1000
    default = None
    if settings.default is not None:
        default = transport_for(settings.default, ca_bundle=cas.get(settings.default.ca_ref or ""), timeout=timeout)
    routes = [
        (r.domain, transport_for(r.server, ca_bundle=cas.get(r.server.ca_ref or ""), timeout=timeout))
        for r in settings.routes
    ]
    resolver = ServiceResolver(settings, default=default, routes=routes, hosts=hosts, system=system_resolver)
    try:
        yield resolver
    finally:
        with anyio.CancelScope(shield=True):
            await resolver.aclose()
