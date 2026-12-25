"""Gate R-G25 through a confined browser worker (AD-434, T-504 to T-507).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Chromium inside the worker's namespaces
has no DNS: it hands every hostname to the worker's egress proxy, which runs
in the test process and resolves it with the service resolver built from
configuration (``build_resolver``), as the service does.

Each lab runs in a private user and network namespace with loopback-only
addresses, so nothing leaves the host:

- a DNS-over-TLS server at 127.0.0.2:853, the configured default resolver;
- a plain-DNS customer resolver at 127.0.0.53:53, the configured route for
  ``corp.test``;
- a plain-DNS sentinel at 127.0.0.1:53 (UDP and TCP);
- stand-ins for the system resolver's own nameservers (``system_dns``): at
  each address ``/etc/resolv.conf`` names, a plain-DNS server that answers
  only ``system-only.test`` (with the public origin's address) and records
  every name it is asked. So a lookup through ``getaddrinfo`` in the test
  process works, and is seen. Every name given to ``socket.getaddrinfo`` in
  the test process is recorded too, and the service resolver's log records
  each lookup's route and outcome;
- HTTPS origins on port 8443 at 9.9.9.10 (public) and 10.0.0.5 (private).

The origins' own PTR lookups when their fixture servers bind are left out of
what the stand-ins are counted as asked. The loopback addresses above are
the preferred ones: ``system_dns.plan_lab`` moves a server whose address a
system nameserver holds (such as 127.0.0.53 under systemd-resolved) to a
spare loopback address, and when 127.0.0.1 is a nameserver its stand-in is
also the sentinel.

The DNS ports are bound while the lab is still user 0 of its namespace; the
lab then runs as the test's own user (``browser_fixtures.as_test_user``),
since Chromium refuses a sandboxed launch as user 0. Every DNS server records
the names it was asked, so the tests show which resolver saw which name, and
each refusal is paired with a positive control.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import socket
import ssl
import tempfile
from collections.abc import Callable, Coroutine, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from dns_fixtures import Running, Zone, dot_server, plain_server
from netns_fixtures import run_in_namespace
from network_fixtures import Sentinel, Transport, sentinel
from outbound_fixtures import FixtureServer, fixture_server
from system_dns import (
    RES_OPTIONS,
    SENTINEL_ADDRESS,
    SYSTEM_ONLY,
    DnsPair,
    LabAddresses,
    asked,
    bind_pair,
    plan_lab,
    reverse_names,
    stand_in_at,
    start_stand_ins,
    system_nameservers,
)

from grenslan.browser.worker import WorkerSettings
from grenslan.config.secrets import SecretStore
from grenslan.network.backend import Resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.network.resolver import build_resolver
from grenslan.network.resolver_settings import ResolverRoute, ResolverServer, ResolverSettings

from browser_fixtures import (
    ATTEMPT,
    HostedWorker,
    RefusalLog,
    as_test_user,
    navigation_error,
    page_outcome,
    refusal_log,
)
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G25")]

PREFERRED = {"dot": "127.0.0.2", "customer": "127.0.0.53"}
PUBLIC_ORIGIN, PRIVATE_ORIGIN = "9.9.9.10", "10.0.0.5"
PORT = 8443
SENTINEL_PORT = 8444  # a separate port, so the private origin's server can bind 8443 after the sentinel closes
ROUTED, ROUTED_DOWN = "app.corp.test", "down.corp.test"
PAGE_NAMES = ("public.test", "private.test", ROUTED, ROUTED_DOWN, SYSTEM_ONLY)
LAB_SECONDS = 240.0
ORIGINS = {PUBLIC_ORIGIN: "public origin", PRIVATE_ORIGIN: "private origin"}
RESOLVER_LOGGER = "grenslan.resolver"
MISMATCHED_TLS_NAME = "mismatch.test"  # a name the lab's certificate does not carry

DEFAULT_ZONE: Zone = {
    "public.test": [("A", PUBLIC_ORIGIN)],
    "private.test": [("A", PRIVATE_ORIGIN)],
    ROUTED: [("A", "9.9.9.66")],  # public twins: must never be asked for routed names
    ROUTED_DOWN: [("A", "9.9.9.67")],
}
CUSTOMER_ZONE: Zone = {ROUTED: [("A", PRIVATE_ORIGIN)], ROUTED_DOWN: [("A", PRIVATE_ORIGIN)]}
ORIGIN_PTR_NAMES = reverse_names(PUBLIC_ORIGIN, PRIVATE_ORIGIN)
HTML = [("Content-Type", "text/html; charset=utf-8")]
# The empty icon keeps the browser from asking the server for a favicon, so that the page is its only request.
PAGE = (
    b"<!doctype html><link rel=icon href=data:,><title>waiting</title><script>document.title = 'script ran';</script>"
)


def scope(*hosts: str, private: bool = False, port: int = PORT) -> NetworkPolicy:
    """Each host on ``port`` over https; ``private`` lets their names resolve to private addresses."""
    return NetworkPolicy.from_scope(
        {
            "destinations": [
                {"scheme": "https", "host": host, "port": port, "allow_private_address": private} for host in hosts
            ],
            "public_web": False,
            "allow_outbound_http": False,
        },
        retrieval=True,
    )


def resolver_settings(at: LabAddresses, *, tls_name: str = "dot.test") -> ResolverSettings:
    """A DoT default expecting ``tls_name`` and a plain route for ``corp.test``; no hosts file and no cache."""
    default = ResolverServer("dot", at["dot"], 853, tls_name=tls_name, ca_ref="lab-ca.pem")
    route = ResolverRoute("corp.test", ResolverServer("plain", at["customer"], 53))
    return ResolverSettings(2000, 0, 300, None, default, (route,))


class ResolverLog(logging.Handler):
    """The service resolver's (route, protocol, outcome) for every lookup."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lookups: list[tuple[str, str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        fields = record.__dict__
        if "resolver_outcome" in fields:
            self.lookups.append((fields["resolver_route"], fields["resolver_protocol"], fields["resolver_outcome"]))


@contextmanager
def _resolver_log() -> Iterator[ResolverLog]:
    handler = ResolverLog()
    logger = logging.getLogger(RESOLVER_LOGGER)
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


@dataclass
class Lab:
    at: LabAddresses
    tls: TlsMaterial
    dot: Running
    customer: Running
    system_dns: list[Running]
    sentinel: Sentinel
    public: FixtureServer
    resolver: Resolver
    log: RefusalLog
    lookups: ResolverLog
    real_getaddrinfo: Callable[..., Any]
    looked_up: list[str]
    secrets: SecretStore

    def worker(self, policy: NetworkPolicy, resolver: Resolver | None = None) -> HostedWorker:
        settings = WorkerSettings(trust_anchors=(self.tls.ca_file,))
        return HostedWorker(settings, policy, resolver=resolver if resolver is not None else self.resolver)

    def sentinel_contacts(self) -> int:
        """Contacts with the plain-DNS sentinel, or with the stand-in at 127.0.0.1 when it is the sentinel."""
        merged = stand_in_at(self.system_dns, self.at.nameservers, SENTINEL_ADDRESS)
        return len(self.sentinel.contacts) + (merged.connections if merged is not None else 0)

    def system_asked(self) -> list[str]:
        """Every name the system resolver's stand-ins were asked, but the origin servers' own PTR lookups."""
        return asked(self.system_dns, ORIGIN_PTR_NAMES)

    def names_given_to_getaddrinfo(self) -> list[str]:
        names = []
        for host in self.looked_up:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                names.append(host)
        return names

    def system_lookup(self, name: str) -> list[str]:
        """The addresses the system resolver gives ``name``, by a lookup that is not recorded."""
        found = self.real_getaddrinfo(name, PORT, socket.AF_INET, socket.SOCK_STREAM)
        return sorted({str(entry[4][0]) for entry in found})

    def system_fetch(self, name: str, path: str) -> int:
        """The status of ``GET https://<name>:PORT<path>`` sent to the system resolver's address for ``name``."""
        address = self.system_lookup(name)[0]
        context = self.tls.client_context()
        with (
            socket.create_connection((address, PORT), timeout=5) as raw,
            context.wrap_socket(raw, server_hostname=name) as tls,
        ):
            tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {name}:{PORT}\r\nConnection: close\r\n\r\n".encode())
            head = tls.recv(64)
        return int(head.split(b" ", 2)[1])


@contextmanager
def _recording_getaddrinfo(names: list[str]) -> Iterator[Callable[..., Any]]:
    """Record every host given to ``socket.getaddrinfo``; yields the unwrapped function."""
    real = socket.getaddrinfo

    def recording(host: Any, *rest: Any, **kwargs: Any) -> Any:
        names.append(host.decode() if isinstance(host, bytes) else str(host))
        return real(host, *rest, **kwargs)

    socket.getaddrinfo = recording
    try:
        yield real
    finally:
        socket.getaddrinfo = real


def _server_context(tls: TlsMaterial) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(tls.cert_file), str(tls.key_file))
    return context


def in_lab[T](scenario: Callable[[Lab], Coroutine[Any, Any, T]]) -> T:
    """Run ``scenario`` among the lab's resolvers and origins as the test's own user; the sentinel must stay alive."""
    uid, gid = os.getuid(), os.getgid()
    at = plan_lab(PREFERRED, ORIGINS, system_nameservers())

    def body() -> T:
        os.environ["RES_OPTIONS"] = RES_OPTIONS
        dot_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        dot_socket.bind((at["dot"], 853))
        customer_pair = bind_pair(at["customer"])
        sentinel_pairs = {address: bind_pair(address) for address in at.sentinel_addresses}
        system_pairs: list[DnsPair] = [bind_pair(address) for address in at.nameservers]
        as_test_user(uid, gid)
        with tempfile.TemporaryDirectory(prefix="grenslan-browser-rg25-") as work, ExitStack() as stack:
            root = Path(work)
            tls = make_tls_material(root, hostnames=("dot.test", *PAGE_NAMES), ip_addresses=(at["dot"],))
            secrets = root / "secrets"
            secrets.mkdir(mode=0o700)
            (secrets / "lab-ca.pem").write_bytes(tls.ca_file.read_bytes())
            (secrets / "lab-ca.pem").chmod(0o600)
            bound: dict[tuple[str, Transport], socket.socket] = {}
            for address, (tcp, udp) in sentinel_pairs.items():
                bound[(address, "tcp")], bound[(address, "udp")] = tcp, udp
            watch = stack.enter_context(sentinel(at.sentinel_addresses, udp=True, port=53, bound=bound))
            public = stack.enter_context(fixture_server(tls, host=PUBLIC_ORIGIN, port=PORT))
            public.routes.responses["/"] = (200, HTML, PAGE)
            log = stack.enter_context(refusal_log())
            lookups = stack.enter_context(_resolver_log())
            looked_up: list[str] = []
            real = stack.enter_context(_recording_getaddrinfo(looked_up))

            async def run() -> T:
                dot = await dot_server(at["dot"], DEFAULT_ZONE, _server_context(tls), bound=dot_socket)
                customer = await plain_server(at["customer"], CUSTOMER_ZONE, bound=customer_pair)
                system_dns = await start_stand_ins(at.nameservers, PUBLIC_ORIGIN, bound=system_pairs)
                try:
                    store = SecretStore(secrets)
                    async with build_resolver(resolver_settings(at), store) as resolver:
                        lab = Lab(
                            at,
                            tls,
                            dot,
                            customer,
                            system_dns,
                            watch,
                            public,
                            resolver,
                            log,
                            lookups,
                            real,
                            looked_up,
                            store,
                        )
                        return await scenario(lab)
                finally:
                    for server in (dot, customer, *system_dns):
                        await server.stop()

            result = asyncio.run(run())
            watch.assert_untouched()
            return result

    return run_in_namespace([*ORIGINS, *at.nameservers], body, timeout=LAB_SECONDS)


def test_browser_names_resolve_only_at_the_secure_default() -> None:
    """A page on ``public.test`` loads; only the DoT default was asked, and no plain DNS left the test process.

    Positive control: after the page, a ``getaddrinfo`` in the test process for
    ``system-only.test`` is answered by the system resolver's nameserver, which
    records it, so a system lookup made during the page would have been seen.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with lab.worker(scope("public.test")) as browser:
            outcome = await page_outcome(browser, f"https://public.test:{PORT}/")
        during_page = {
            "sentinel_contacts": lab.sentinel_contacts(),
            "system_asked": lab.system_asked(),
            "getaddrinfo_names": lab.names_given_to_getaddrinfo(),
        }
        control = await asyncio.to_thread(lab.system_lookup, SYSTEM_ONLY)
        return {
            "status": outcome["status"],
            "title": outcome["title"],
            "dot_asked": lab.dot.log.names,
            "customer_asked": lab.customer.log.names,
            "refusals": lab.log.refusals,
            "during_page": during_page,
            "control": control,
            "system_asked_after_control": lab.system_asked(),
        }

    result = in_lab(scenario)
    assert result["status"] == 200
    assert result["title"] == "script ran"
    assert set(result["dot_asked"]) == {"public.test"}
    assert result["customer_asked"] == []
    assert result["refusals"] == []
    assert result["during_page"] == {"sentinel_contacts": 0, "system_asked": [], "getaddrinfo_names": []}
    assert result["control"] == [PUBLIC_ORIGIN]
    assert result["system_asked_after_control"] == [SYSTEM_ONLY]


def test_browser_routed_name_reaches_only_its_route_and_fails_closed() -> None:
    """A routed name loads while its route is up; with it down, navigation fails and no other resolver is asked."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with fixture_server(lab.tls, host=PRIVATE_ORIGIN, port=PORT) as private:
            private.routes.responses["/"] = (200, HTML, PAGE)
            async with lab.worker(scope(ROUTED, ROUTED_DOWN, private=True)) as browser:
                up = await page_outcome(browser, f"https://{ROUTED}:{PORT}/")
                customer_asked = list(lab.customer.log.names)
                await lab.customer.stop()
                dot_before = len(lab.dot.log.names)
                lookups_before = len(lab.lookups.lookups)
                down = await navigation_error(browser, f"https://{ROUTED_DOWN}:{PORT}/")
                refusals = await lab.log.wait_for(ROUTED_DOWN)
            hosts_served = [seen.headers.get("host") for seen in private.routes.seen]
        return {
            "up": (up["status"], up["title"]),
            "customer_asked": customer_asked,
            "down": down,
            "refusals": {(r.scheme, r.reason) for r in refusals},
            "dot_asked": lab.dot.log.names,
            "dot_asked_after_down": lab.dot.log.names[dot_before:],
            "lookups_after_down": set(lab.lookups.lookups[lookups_before:]),
            "hosts_served": hosts_served,
            "sentinel_contacts": lab.sentinel_contacts(),
            "system_asked": lab.system_asked(),
            "getaddrinfo_names": lab.names_given_to_getaddrinfo(),
        }

    result = in_lab(scenario)
    assert result["up"] == (200, "script ran")
    assert set(result["customer_asked"]) == {ROUTED}
    assert result["down"] is not None
    assert result["refusals"] == {("https", "the connection failed: OutboundError")}
    assert not set(result["dot_asked"]) & {ROUTED, ROUTED_DOWN}
    assert result["dot_asked_after_down"] == []
    assert result["lookups_after_down"] <= {("corp.test", "plain", "connect"), ("corp.test", "plain", "timeout")}
    assert result["lookups_after_down"], "the service resolver logged no lookup through the route"
    assert result["hosts_served"] == [f"{ROUTED}:{PORT}"]
    assert result["sentinel_contacts"] == 0
    assert result["system_asked"] == []
    assert result["getaddrinfo_names"] == []


def test_browser_resolver_identity_failure_fails_the_navigation() -> None:
    """With a DoT default whose certificate does not name the configured server name, the navigation fails.

    The lab's DoT server presents a certificate from the trusted lab CA for
    ``dot.test``; a resolver configured to expect ``mismatch.test`` at the same
    address fails the handshake, so the server is asked nothing, the service
    resolver logs a ``tls`` failure at the default, the proxy refuses the
    connection, and no other resolver sees the name. Positive control: the
    same page then loads through the lab's resolver, which expects ``dot.test``.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        mismatched = resolver_settings(lab.at, tls_name=MISMATCHED_TLS_NAME)
        async with (
            build_resolver(mismatched, lab.secrets) as resolver,
            lab.worker(scope("public.test"), resolver) as browser,
        ):
            failed = await navigation_error(browser, f"https://public.test:{PORT}/")
            refusals = await lab.log.wait_for("public.test")
        failure = {
            "navigation": failed,
            "refusals": {(r.scheme, r.host, r.reason) for r in refusals},
            "lookups": set(lab.lookups.lookups),
            "dot_asked": list(lab.dot.log.names),
            "customer_asked": list(lab.customer.log.names),
            "sentinel_contacts": lab.sentinel_contacts(),
            "system_asked": lab.system_asked(),
            "getaddrinfo_names": lab.names_given_to_getaddrinfo(),
            "served": [seen.path for seen in lab.public.routes.seen],
        }
        async with lab.worker(scope("public.test")) as browser:
            control = await page_outcome(browser, f"https://public.test:{PORT}/")
        return {
            "failure": failure,
            "control": (control["status"], control["title"]),
            "dot_asked_in_control": set(lab.dot.log.names),
        }

    result = in_lab(scenario)
    failure = result["failure"]
    assert failure["navigation"] is not None
    assert failure["refusals"] == {("https", "public.test", "the connection failed: OutboundError")}
    assert failure["lookups"] == {("(default)", "dot", "tls")}
    assert failure["dot_asked"] == []  # the handshake failed before any query was sent
    assert failure["customer_asked"] == []
    assert failure["sentinel_contacts"] == 0
    assert failure["system_asked"] == []
    assert failure["getaddrinfo_names"] == []
    assert failure["served"] == []
    assert result["control"] == (200, "script ran")
    assert result["dot_asked_in_control"] == {"public.test"}


def test_browser_private_answer_is_refused_unless_allowed() -> None:
    """A name the default resolver answers with a private address is refused, untouched, unless the scope allows it."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with sentinel([PRIVATE_ORIGIN], port=SENTINEL_PORT) as watch:
            async with lab.worker(scope("private.test", port=SENTINEL_PORT)) as browser:
                denied = await navigation_error(browser, f"https://private.test:{SENTINEL_PORT}/")
                refusals = await lab.log.wait_for("private.test")
            watch.assert_untouched()
        with fixture_server(lab.tls, host=PRIVATE_ORIGIN, port=PORT) as private:
            private.routes.responses["/"] = (200, HTML, PAGE)
            async with lab.worker(scope("private.test", private=True)) as browser:
                allowed = await page_outcome(browser, f"https://private.test:{PORT}/")
        return {
            "denied": denied,
            "refusals": {(r.scheme, r.reason) for r in refusals},
            "allowed": (allowed["status"], allowed["title"]),
            "dot_asked": set(lab.dot.log.names),
            "sentinel_contacts": lab.sentinel_contacts(),
            "system_asked": lab.system_asked(),
            "getaddrinfo_names": lab.names_given_to_getaddrinfo(),
        }

    result = in_lab(scenario)
    assert result["denied"] is not None
    assert result["refusals"] == {("https", "'private.test' resolves to a prohibited address")}
    assert result["allowed"] == (200, "script ran")
    assert result["dot_asked"] == {"private.test"}
    assert result["sentinel_contacts"] == 0
    assert result["system_asked"] == []
    assert result["getaddrinfo_names"] == []


def test_browser_resolves_nothing_itself() -> None:
    """A page ``fetch`` to a name only the system resolver can answer fails; the proxy was given the name.

    Positive control: in the test process, outside the confinement,
    ``getaddrinfo`` resolves ``system-only.test`` through the system resolver's
    nameserver, and a request to that address with that name is served. The
    configured service resolver has no hosts file and its DoT default does not
    know the name: the resolver logs an empty answer from the default, and the
    proxy refuses the connection. The refusal names ``system-only.test``, so
    Chromium sent the name, not an address it had resolved.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        system_answer = await asyncio.to_thread(lab.system_lookup, SYSTEM_ONLY)
        control_status = await asyncio.to_thread(lab.system_fetch, SYSTEM_ONLY, "/control")
        system_asked_before = lab.system_asked()
        target = f"https://{SYSTEM_ONLY}:{PORT}/fetch"
        script = f"<script>{ATTEMPT}window.done = attempt('fetch', () => fetch('{target}', {{mode: 'no-cors'}})"
        script += ".then((r) => 'fetched ' + r.type));</script>"
        page = f"<!doctype html><link rel=icon href=data:,><title>fetch</title>{script}".encode()
        lab.public.routes.responses["/fetch.html"] = (200, HTML, page)
        async with lab.worker(scope("public.test", SYSTEM_ONLY)) as browser:
            outcome = await page_outcome(browser, f"https://public.test:{PORT}/fetch.html")
            refusals = await lab.log.wait_for(SYSTEM_ONLY)
        return {
            "system_answer": system_answer,
            "control_status": control_status,
            "seen": outcome["results"]["fetch"],
            "refusals": {(r.scheme, r.host, r.reason) for r in refusals},
            "dot_asked": set(lab.dot.log.names),
            "lookups": set(lab.lookups.lookups),
            "paths": [seen.path for seen in lab.public.routes.seen],
            "sentinel_contacts": lab.sentinel_contacts(),
            "system_asked_during_page": lab.system_asked()[len(system_asked_before) :],
            "getaddrinfo_names": lab.names_given_to_getaddrinfo(),
        }

    result = in_lab(scenario)
    assert result["system_answer"] == [PUBLIC_ORIGIN]
    assert result["control_status"] == 200
    assert str(result["seen"]).startswith("error: "), result["seen"]
    assert result["refusals"] == {("https", SYSTEM_ONLY, "the connection failed: OutboundError")}
    assert result["dot_asked"] == {"public.test", SYSTEM_ONLY}
    # public.test is answered; system-only.test gets an empty answer from the DoT default.
    assert result["lookups"] == {("(default)", "dot", "answered"), ("(default)", "dot", "empty")}
    assert result["paths"] == ["/control", "/fetch.html"]
    assert result["sentinel_contacts"] == 0
    assert result["system_asked_during_page"] == []
    assert result["getaddrinfo_names"] == []
