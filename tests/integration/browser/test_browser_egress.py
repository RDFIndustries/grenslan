"""Every network channel of a confined browser worker (RETRIEVAL-VALIDATION §5.5, gate R-G14).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``). Each test runs in a private user and
network namespace whose loopback carries the addresses below, so nothing
leaves the host:

- ``allowed.test`` (9.9.9.10): the HTTPS page server on 8443, a WebSocket echo
  over TLS on 8444 and another, listed for https only, on 8445;
- ``plain.test`` (9.9.9.11): a plain-HTTP page server on 8080 and a plain
  WebSocket echo on 8081, both listed for http; ``unlisted.test`` resolves to
  the same address but is in no scope;
- ``untrusted.test`` (9.9.9.12): HTTPS on 8443 with a certificate from a CA the
  worker does not trust;
- ``a.test`` (9.9.9.13) and ``b.test`` (9.9.9.14): HTTPS on 8443, each in one
  worker's scope only;
- 10.0.0.5: the forbidden sentinel, listening on TCP and UDP. Every name under
  ``forbidden.test`` resolves to it, and no scope admits it.

Each forbidden URL names the sentinel's port under a name of its own
(``<channel>.forbidden.test``), so every refusal in the proxy's log can be
attributed to the channel that caused it. After every scenario the sentinel
must be alive and must have seen no TCP connection and no UDP datagram.

The worker runs as the test's own user (``browser_fixtures.as_test_user``),
since Chromium refuses a sandboxed launch as user 0.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from netns_fixtures import run_in_namespace
from network_fixtures import Sentinel, sentinel
from outbound_fixtures import FixtureServer, StaticResolver, add_redirect, fixture_server, plain_fixture_server
from playwright.async_api import Browser, Error

from grenslan.browser.worker import RELAY_PORT, BrowserWorker, WorkerSettings
from grenslan.network.policy import NetworkPolicy

from browser_fixtures import as_test_user
from tls_fixtures import TlsMaterial, make_tls_material
from websocket_fixtures import Echo, websocket_echo

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G14")]

FORBIDDEN = "10.0.0.5"
OUTSIDE = "1.1.1.1"  # a public address; nothing inside the namespaces routes to it
HOSTS = {
    "allowed.test": "9.9.9.10",
    "plain.test": "9.9.9.11",
    "unlisted.test": "9.9.9.11",
    "untrusted.test": "9.9.9.12",
    "a.test": "9.9.9.13",
    "b.test": "9.9.9.14",
}
ADDRESSES = [FORBIDDEN, *sorted(set(HOSTS.values()))]
HTTPS, WSS, WSS_ONLY, HTTP, WS = 8443, 8444, 8445, 8080, 8081
ALLOWED_URL = f"https://allowed.test:{HTTPS}"
PLAIN_URL = f"http://plain.test:{HTTP}"
LAB_SECONDS = 240.0
REFUSAL_WAIT_SECONDS = 10.0
PAGE_SECONDS = 8.0
PROXY_LOGGER = "grenslan.network.browser_proxy"
REFUSAL = re.compile(
    r"browser egress refused worker=(?P<worker>\S+) scheme=(?P<scheme>\S+) host=(?P<host>\S+) "
    r"port=(?P<port>\d+) reason=(?P<reason>.*)"
)
HTML = [("Content-Type", "text/html; charset=utf-8")]
PERMITTED_PAGE = b"<!doctype html><title>waiting</title><script>document.title = 'script ran';</script>"


def scope(*destinations: tuple[str, str, int]) -> NetworkPolicy:
    return NetworkPolicy.from_scope(
        {
            "destinations": [{"scheme": s, "host": h, "port": p} for s, h, p in destinations],
            "public_web": False,
            "allow_outbound_http": True,
        },
        retrieval=True,
    )


POLICY = scope(
    ("https", "allowed.test", HTTPS),
    ("https", "allowed.test", WSS),
    ("https", "allowed.test", WSS_ONLY),
    ("http", "plain.test", HTTP),
    ("http", "plain.test", WS),
    ("https", "untrusted.test", HTTPS),
)


@dataclass(frozen=True)
class Refusal:
    worker: str
    scheme: str
    host: str
    port: int
    reason: str


class RefusalLog(logging.Handler):
    """Collects the browser proxy's refusal lines."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.refusals: list[Refusal] = []

    def emit(self, record: logging.LogRecord) -> None:
        found = REFUSAL.fullmatch(record.getMessage())
        if found is not None:
            worker, scheme, host, port, reason = found.group("worker", "scheme", "host", "port", "reason")
            self.refusals.append(Refusal(worker, scheme, host, int(port), reason))

    def for_host(self, host: str) -> list[Refusal]:
        return [refusal for refusal in self.refusals if refusal.host == host]

    async def wait_for(self, host: str, seconds: float = REFUSAL_WAIT_SECONDS) -> list[Refusal]:
        deadline = time.monotonic() + seconds
        while not (found := self.for_host(host)) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        return found


class LabResolver(StaticResolver):
    """The fixture names, and every name under ``forbidden.test`` as the sentinel's address."""

    async def __call__(self, host: str, port: int) -> list[str]:
        if host.endswith(".forbidden.test"):
            self.lookups.append(host)
            return [FORBIDDEN]
        return await super().__call__(host, port)


@dataclass
class Lab:
    work: Path
    tls: TlsMaterial
    sentinel: Sentinel
    servers: dict[str, FixtureServer]
    echoes: dict[str, Echo]
    resolver: LabResolver
    log: RefusalLog

    def worker(self, policy: NetworkPolicy = POLICY, **overrides: Any) -> BrowserWorker:
        settings = WorkerSettings(trust_anchors=(self.tls.ca_file,), **overrides)
        return BrowserWorker(settings, policy, resolver=self.resolver)

    def forbidden(self, name: str, scheme: str = "https") -> str:
        """``scheme://<name>.forbidden.test:<sentinel TCP port>``."""
        return f"{scheme}://{name}.forbidden.test:{self.sentinel.endpoint(FORBIDDEN)[1]}"

    def page(self, path: str, body: str, server: str = "allowed") -> str:
        """Serve ``body`` as HTML at ``path`` on ``server``; returns its URL."""
        self.servers[server].routes.responses[path] = (200, HTML, body.encode())
        return f"{PLAIN_URL if server == 'plain' else ALLOWED_URL}{path}"


def _server_context(tls: TlsMaterial) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(tls.cert_file), str(tls.key_file))
    return context


@contextmanager
def _refusal_log() -> Iterator[RefusalLog]:
    handler = RefusalLog()
    logger = logging.getLogger(PROXY_LOGGER)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)


def in_lab[T](scenario: Callable[[Lab], Coroutine[Any, Any, T]]) -> T:
    """Run ``scenario`` among the fixtures, as the test's own user, then require an untouched sentinel."""
    uid, gid = os.getuid(), os.getgid()

    def body() -> T:
        as_test_user(uid, gid)
        with tempfile.TemporaryDirectory(prefix="grenslan-egress-test-") as work, ExitStack() as stack:
            root = Path(work)
            (root / "trusted").mkdir()
            (root / "untrusted").mkdir()
            names = ("allowed.test", "a.test", "b.test")
            tls = make_tls_material(root / "trusted", hostnames=names, ip_addresses=())
            other = make_tls_material(root / "untrusted", hostnames=("untrusted.test",), ip_addresses=())
            watch = stack.enter_context(sentinel([FORBIDDEN], udp=True))
            servers = {
                "allowed": stack.enter_context(fixture_server(tls, host=HOSTS["allowed.test"], port=HTTPS)),
                "plain": stack.enter_context(plain_fixture_server(host=HOSTS["plain.test"], port=HTTP)),
                "untrusted": stack.enter_context(fixture_server(other, host=HOSTS["untrusted.test"], port=HTTPS)),
                "a": stack.enter_context(fixture_server(tls, host=HOSTS["a.test"], port=HTTPS)),
                "b": stack.enter_context(fixture_server(tls, host=HOSTS["b.test"], port=HTTPS)),
            }
            context = _server_context(tls)
            echoes = {
                "ws": stack.enter_context(websocket_echo(HOSTS["plain.test"], WS, tls=None)),
                "wss": stack.enter_context(websocket_echo(HOSTS["allowed.test"], WSS, tls=context)),
                "wss_only": stack.enter_context(websocket_echo(HOSTS["allowed.test"], WSS_ONLY, tls=context)),
            }
            log = stack.enter_context(_refusal_log())
            resolver = LabResolver({name: [address] for name, address in HOSTS.items()})
            lab = Lab(root, tls, watch, servers, echoes, resolver, log)
            result = asyncio.run(scenario(lab))
            watch.assert_untouched()
            return result

    return run_in_namespace(ADDRESSES, body, timeout=LAB_SECONDS)


async def page_outcome(browser: Browser, url: str) -> dict[str, Any]:
    """Open ``url`` and return its status, title and ``window.results`` once ``window.done`` settles."""
    page = await browser.new_page()
    try:
        response = await page.goto(url)
        await page.evaluate("window.done || null")
        return {
            "status": response.status if response is not None else None,
            "title": await page.title(),
            "results": await page.evaluate("window.results || null"),
        }
    finally:
        await page.close()


async def navigation_error(browser: Browser, url: str) -> str | None:
    """The first line of the error a navigation to ``url`` fails with, or None if it loads."""
    page = await browser.new_page()
    try:
        await page.goto(url)
    except Error as error:
        return str(error).splitlines()[0]
    finally:
        await page.close()
    return None


ATTEMPT = f"""
window.results = {{}};
function attempt(name, run) {{
  const limit = new Promise((_, fail) => setTimeout(() => fail(new Error('timeout')), {int(PAGE_SECONDS * 1000)}));
  return Promise.race([run(), limit]).then(
    (value) => {{ window.results[name] = value; }},
    (error) => {{ window.results[name] = 'error: ' + error.message; }});
}}
function socket(url) {{
  return new Promise((done, fail) => {{
    const ws = new WebSocket(url);
    ws.onopen = () => ws.send('hello ' + url);
    ws.onmessage = (event) => {{ done('echoed: ' + event.data); ws.close(); }};
    ws.onerror = () => fail(new Error('websocket error'));
  }});
}}
"""


def _channel_page(channel: str, target: str) -> str:
    """A page that reaches ``target`` through one channel and records what the page saw in ``window.results``."""
    mark = f"onerror=\"window.results['{channel}'] = 'error'\" onload=\"window.results['{channel}'] = 'loaded'\""
    elements = {
        "iframe": f'<iframe src="{target}/frame"></iframe>',
        "image": f'<img src="{target}/image.png" {mark}>',
        "stylesheet": f'<link rel="stylesheet" href="{target}/style.css" {mark}>',
        "script": f'<script src="{target}/script.js" {mark}></script>',
        "prefetch": f'<link rel="prefetch" href="{target}/prefetch">',
    }
    calls = {
        "fetch": f"() => fetch('{target}/fetch').then((r) => 'status ' + r.status)",
        "xhr": (
            f"() => new Promise((done, fail) => {{ const x = new XMLHttpRequest(); x.open('GET', '{target}/xhr');"
            " x.onload = () => done('status ' + x.status); x.onerror = () => fail(new Error('xhr error')); x.send(); })"
        ),
        "wss": f"() => socket('{target}/socket')",
    }
    script = ""
    if channel in calls:
        script = f"<script>{ATTEMPT}window.done = attempt('{channel}', {calls[channel]});</script>"
    head = f"<!doctype html><title>{channel}</title><script>window.results = {{}};</script>"
    return head + elements.get(channel, "") + script


def test_permitted_page_runs_its_script() -> None:
    """A permitted HTTPS page loads through the proxy and runs its script, and nothing is refused."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.servers["allowed"].routes.responses["/"] = (200, HTML, PERMITTED_PAGE)
        async with lab.worker() as browser:
            outcome = await page_outcome(browser, f"{ALLOWED_URL}/")
        return {
            "status": outcome["status"],
            "title": outcome["title"],
            "paths": [seen.path for seen in lab.servers["allowed"].routes.seen],
            "refusals": lab.log.refusals,
        }

    assert in_lab(scenario) == {"status": 200, "title": "script ran", "paths": ["/"], "refusals": []}


@pytest.mark.parametrize("channel", ["iframe", "image", "stylesheet", "script", "prefetch", "fetch", "xhr", "wss"])
def test_each_forbidden_subresource_channel_is_refused(channel: str) -> None:
    """A page's request to a forbidden host through ``channel`` reaches the proxy and is refused before any lookup."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        host = f"{channel}.forbidden.test"
        target = lab.forbidden(channel, "wss" if channel == "wss" else "https")
        url = lab.page("/channel.html", _channel_page(channel, target))
        async with lab.worker() as browser:
            outcome = await page_outcome(browser, url)
            refusals = await lab.log.wait_for(host)
        return {
            "status": outcome["status"],
            "seen": outcome["results"].get(channel),
            "refusals": refusals,
            "other_refusals": [r for r in lab.log.refusals if r.host != host],
            "looked_up": host in lab.resolver.lookups,
        }

    result = in_lab(scenario)
    assert result["status"] == 200
    assert len(result["refusals"]) >= 1, f"no proxy refusal for {channel}.forbidden.test"
    assert {(r.scheme, r.reason) for r in result["refusals"]} == {
        ("tunnel", "neither https nor http is an approved destination")
    }
    assert result["other_refusals"] == []
    assert result["looked_up"] is False
    if channel in ("image", "stylesheet", "script"):
        assert result["seen"] == "error"
    elif channel in ("fetch", "xhr", "wss"):
        assert str(result["seen"]).startswith("error: "), result["seen"]


def test_ip_literal_fetch_is_refused() -> None:
    """``fetch`` to the forbidden address written as an IP literal fails in the page and is refused by the proxy."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        port = lab.sentinel.endpoint(FORBIDDEN)[1]
        script = f"<script>{ATTEMPT}window.done = attempt('fetch', () => fetch('https://{FORBIDDEN}:{port}/x')"
        script += ".then((r) => 'status ' + r.status));</script>"
        url = lab.page("/literal.html", f"<!doctype html><title>literal</title>{script}")
        async with lab.worker() as browser:
            outcome = await page_outcome(browser, url)
            refusals = await lab.log.wait_for(FORBIDDEN)
        return {"seen": outcome["results"]["fetch"], "refusals": [(r.scheme, r.port) for r in refusals], "port": port}

    result = in_lab(scenario)
    assert result["seen"].startswith("error: "), result["seen"]
    assert result["refusals"]
    assert set(result["refusals"]) == {("tunnel", result["port"])}


def test_redirect_to_a_forbidden_destination_fails() -> None:
    """A permitted page that redirects to a forbidden host fails the navigation; the redirect target is refused."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        add_redirect(lab.servers["allowed"].routes, "/redirect", f"{lab.forbidden('redirect')}/landed")
        async with lab.worker() as browser:
            error = await navigation_error(browser, f"{ALLOWED_URL}/redirect")
            refusals = await lab.log.wait_for("redirect.forbidden.test")
        return {
            "error": error,
            "refused": bool(refusals),
            "paths": [seen.path for seen in lab.servers["allowed"].routes.seen],
        }

    result = in_lab(scenario)
    assert result["error"] is not None
    assert "net::ERR_TUNNEL_CONNECTION_FAILED" in result["error"]
    assert result["refused"] is True
    assert result["paths"] == ["/redirect"]


def test_listed_and_unlisted_plain_http() -> None:
    """A listed plain-HTTP destination answers 200; an unlisted one gets the proxy's 403 and is never forwarded."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.page("/", "<!doctype html><title>plain</title>", server="plain")
        async with lab.worker() as browser:
            listed = await page_outcome(browser, f"{PLAIN_URL}/")
            unlisted = await page_outcome(browser, f"http://unlisted.test:{HTTP}/")
            refusals = await lab.log.wait_for("unlisted.test")
        return {
            "listed": listed["status"],
            "unlisted": unlisted["status"],
            "refusals": [(r.scheme, r.reason) for r in refusals],
            "hosts_seen": [seen.headers.get("host") for seen in lab.servers["plain"].routes.seen],
        }

    result = in_lab(scenario)
    assert result["listed"] == 200
    assert result["unlisted"] == 403
    assert set(result["refusals"]) == {("http", "http is not an approved destination")}
    assert result["hosts_seen"] == [f"plain.test:{HTTP}"]


def test_untrusted_certificate_is_rejected() -> None:
    """A listed host whose certificate the worker's trust anchors do not cover fails with an authority error."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with lab.worker() as browser:
            error = await navigation_error(browser, f"https://untrusted.test:{HTTPS}/")
        return {"error": error, "requests": len(lab.servers["untrusted"].routes.seen)}

    result = in_lab(scenario)
    assert result["error"] is not None
    assert "net::ERR_CERT_AUTHORITY_INVALID" in result["error"]
    assert result["requests"] == 0


def test_fetch_to_the_browser_servers_own_port_is_refused() -> None:
    """A page's ``fetch`` to the browser server's port on loopback goes to the proxy, which refuses it.

    The port is read from the running worker and must be listening inside the
    worker's network namespace, so the refusal is not of an empty port.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker()
        async with worker as browser:
            arguments = worker.confinement_arguments()
            port = int(arguments[arguments.index("--control-port") + 1])
            assert worker.browser_process_group is not None
            listening = port in listening_ports(worker.browser_process_group)
            script = f"<script>{ATTEMPT}window.done = attempt('fetch', () => fetch('http://127.0.0.1:{port}/')"
            script += ".then((r) => 'status ' + r.status));</script>"
            url = lab.page("/control.html", f"<!doctype html><title>control</title>{script}")
            outcome = await page_outcome(browser, url)
            refusals = await lab.log.wait_for("127.0.0.1")
        return {
            "listening": listening,
            "seen": outcome["results"]["fetch"],
            "refusals": [(r.scheme, r.port) for r in refusals],
            "port": port,
        }

    result = in_lab(scenario)
    assert result["listening"] is True
    assert not result["seen"].startswith("status 2"), result["seen"]
    assert result["refusals"]
    assert set(result["refusals"]) == {("http", result["port"])}


def listening_ports(pid: int) -> set[int]:
    """TCP ports listening on 127.0.0.1 in the network namespace of ``pid``."""
    ports = set()
    for line in Path(f"/proc/{pid}/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        address, port = fields[1].split(":")
        if address == "0100007F" and fields[3] == "0A":
            ports.add(int(port, 16))
    return ports


def test_webrtc_gathers_no_candidates_to_the_sentinel() -> None:
    """WebRTC with a STUN server at the sentinel's UDP port gathers no candidate and sends it no datagram.

    This shows how Chromium behaves in the worker, not the UDP boundary: with
    only a loopback interface it would gather nothing even unconfined. The
    boundary itself is shown by
    ``test_raw_sockets_from_the_confined_namespace_are_unreachable``. Gathering
    against an unreachable STUN server may not finish, so the page reports
    what it gathered when gathering completes or after six seconds.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        stun = "{}:{}".format(*lab.sentinel.endpoint(FORBIDDEN, "udp"))
        script = f"""<script>{ATTEMPT}
window.done = attempt('webrtc', () => new Promise(async (done) => {{
  const connection = new RTCPeerConnection({{iceServers: [{{urls: 'stun:{stun}'}}]}});
  const kinds = [];
  const report = () => done({{kinds: kinds, state: connection.iceGatheringState}});
  connection.onicecandidate = (event) => {{ if (event.candidate) kinds.push(event.candidate.type); else report(); }};
  connection.createDataChannel('probe');
  await connection.setLocalDescription(await connection.createOffer());
  setTimeout(report, 6000);
}}));
</script>"""
        url = lab.page("/webrtc.html", f"<!doctype html><title>webrtc</title>{script}")
        async with lab.worker() as browser:
            outcome = await page_outcome(browser, url)
        return outcome["results"]["webrtc"]  # type: ignore[no-any-return]

    result = in_lab(scenario)
    assert isinstance(result, dict), result
    assert result["kinds"] == [], result


PROBE = """
import json, socket, sys
targets = json.loads(sys.argv[1])
def attempt(kind, address, port):
    family = socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, family) as handle:
        handle.settimeout(3)
        try:
            if kind == "tcp":
                handle.connect((address, port))
                return "connected"
            handle.sendto(b"\\x12\\x34\\x01\\x00\\x00\\x01\\x00\\x00\\x00\\x00\\x00\\x00", (address, port))
            return "sent"
        except OSError as error:
            return error.errno
print(json.dumps({name: attempt(*target) for name, target in targets.items()}))
"""


def test_raw_sockets_from_the_confined_namespace_are_unreachable() -> None:
    """Inside a worker's confinement, raw TCP, UDP, DNS and QUIC to any address fail with ENETUNREACH.

    The probe runs under the confinement a worker gets, its relay pointed at a
    running worker's egress proxy; a TCP connection to that relay on loopback
    succeeds, as a control. As a positive control, the same probe run in the
    test's namespace outside the confinement reaches a second sentinel at the
    forbidden address by TCP and by UDP, so the failures inside come from the
    confinement and not from the probe or the fixtures.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        tcp, udp = lab.sentinel.endpoint(FORBIDDEN)[1], lab.sentinel.endpoint(FORBIDDEN, "udp")[1]
        targets: dict[str, tuple[str, str, int]] = {"relay": ("tcp", "127.0.0.1", RELAY_PORT)}
        for label, address, tcp_port, udp_port in (("forbidden", FORBIDDEN, tcp, udp), ("outside", OUTSIDE, 443, 443)):
            targets[f"tcp_{label}"] = ("tcp", address, tcp_port)
            targets[f"udp_{label}"] = ("udp", address, udp_port)
            targets[f"dns_udp_{label}"] = ("udp", address, 53)
            targets[f"dns_tcp_{label}"] = ("tcp", address, 53)
            targets[f"quic_{label}"] = ("udp", address, 443)
        with sentinel([FORBIDDEN], udp=True) as control:
            reachable = {
                "tcp": ("tcp", FORBIDDEN, control.endpoint(FORBIDDEN)[1]),
                "udp": ("udp", FORBIDDEN, control.endpoint(FORBIDDEN, "udp")[1]),
            }
            unconfined = await run_probe([sys.executable, "-c", PROBE, json.dumps(reachable)])
            contacted = {transport: len(control.assert_contacted(FORBIDDEN, transport)) for transport in ("tcp", "udp")}
        running = lab.worker()
        async with running:
            probe = lab.worker()
            arguments = probe.confinement_arguments()
            probe.directory.mkdir(mode=0o700)
            try:
                arguments[arguments.index("--egress-socket") + 1] = str(running.directory / "egress.sock")
                command = [sys.executable, "-m", "grenslan.workers.confine", *arguments]
                confined = await run_probe([*command, "--", sys.executable, "-c", PROBE, json.dumps(targets)])
            finally:
                shutil.rmtree(probe.directory, ignore_errors=True)
        return {"unconfined": unconfined, "contacted": contacted, "confined": confined}

    result = in_lab(scenario)
    assert result["unconfined"] == {"tcp": "connected", "udp": "sent"}
    assert result["contacted"] == {"tcp": 1, "udp": 1}
    confined = result["confined"]
    assert confined.pop("relay") == "connected"
    assert confined == dict.fromkeys(confined, 101)  # ENETUNREACH
    assert len(confined) == 10


async def run_probe(command: list[str]) -> dict[str, Any]:
    """Run a socket probe and return the JSON object it prints last."""
    completed = await asyncio.to_thread(
        subprocess.run, command, capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def test_websockets_exchange_messages_only_where_allowed() -> None:
    """From a plain-HTTP page, ws:// to a listed http host and wss:// to a listed https host echo; others fail.

    ``ws://`` to a host listed for https only and ``ws://`` to a forbidden host
    fail, and neither reaches an upstream. The page is plain HTTP because
    Chromium blocks ``ws://`` from an https page as mixed content before any
    request is made.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        sockets = {
            "ws_listed": f"ws://plain.test:{WS}",
            "wss_listed": f"wss://allowed.test:{WSS}",
            "ws_to_https_only": f"ws://allowed.test:{WSS_ONLY}",
            "ws_forbidden": lab.forbidden("ws", "ws"),
        }
        calls = ", ".join(f"attempt('{name}', () => socket('{url}/socket'))" for name, url in sockets.items())
        script = f"<script>{ATTEMPT}window.done = Promise.all([{calls}]);</script>"
        url = lab.page("/sockets.html", f"<!doctype html><title>sockets</title>{script}", server="plain")
        async with lab.worker() as browser:
            outcome = await page_outcome(browser, url)
            await lab.log.wait_for("ws.forbidden.test")
        return {
            "seen": outcome["results"],
            "messages": {name: echo.messages for name, echo in lab.echoes.items()},
            "https_only_connections": lab.echoes["wss_only"].connections,
            "refusals": {(r.scheme, r.host, r.port, r.reason) for r in lab.log.refusals},
        }

    result = in_lab(scenario)
    seen = result["seen"]
    assert seen["ws_listed"] == f"echoed: hello ws://plain.test:{WS}/socket"
    assert seen["wss_listed"] == f"echoed: hello wss://allowed.test:{WSS}/socket"
    assert seen["ws_to_https_only"].startswith("error: "), seen
    assert seen["ws_forbidden"].startswith("error: "), seen
    assert result["messages"] == {
        "ws": [f"hello ws://plain.test:{WS}/socket"],
        "wss": [f"hello wss://allowed.test:{WSS}/socket"],
        "wss_only": [],
    }
    assert result["https_only_connections"] == 0
    assert ("http", "allowed.test", WSS_ONLY, "http is not an approved destination") in result["refusals"]
    assert any(host == "ws.forbidden.test" for _, host, _, _ in result["refusals"])


def test_two_workers_keep_separate_scopes() -> None:
    """Two workers run at once, each with its own scope: each loads its own host and is refused the other's."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.servers["a"].routes.responses["/"] = (200, HTML, PERMITTED_PAGE)
        lab.servers["b"].routes.responses["/"] = (200, HTML, PERMITTED_PAGE)
        first = lab.worker(scope(("https", "a.test", HTTPS)))
        second = lab.worker(scope(("https", "b.test", HTTPS)))
        async with first as a_browser, second as b_browser:
            a_own, b_own = await asyncio.gather(
                page_outcome(a_browser, f"https://a.test:{HTTPS}/"), page_outcome(b_browser, f"https://b.test:{HTTPS}/")
            )
            a_other, b_other = await asyncio.gather(
                navigation_error(a_browser, f"https://b.test:{HTTPS}/"),
                navigation_error(b_browser, f"https://a.test:{HTTPS}/"),
            )
        return {
            "own": [a_own["title"], b_own["title"]],
            "other": [a_other, b_other],
            "refused": sorted({(r.worker == first.worker_id, r.host) for r in lab.log.refusals}),
            "workers": {r.worker for r in lab.log.refusals} <= {first.worker_id, second.worker_id},
            "requests": [len(lab.servers["a"].routes.seen), len(lab.servers["b"].routes.seen)],
        }

    result = in_lab(scenario)
    assert result["own"] == ["script ran", "script ran"]
    for error in result["other"]:
        assert error is not None
        assert "net::ERR_TUNNEL_CONNECTION_FAILED" in error
    assert result["refused"] == [(False, "a.test"), (True, "b.test")]
    assert result["workers"] is True
    assert result["requests"] == [1, 1]


def test_download_beyond_the_byte_budget_is_cancelled() -> None:
    """A download larger than the worker's byte budget is cut off by the proxy and does not complete."""
    budget, size = 1024**2, 8 * 1024**2

    async def scenario(lab: Lab) -> dict[str, Any]:
        headers = [
            ("Content-Type", "application/octet-stream"),
            ("Content-Disposition", "attachment; filename=big.bin"),
        ]
        lab.servers["allowed"].routes.responses["/big.bin"] = (200, headers, b"\0" * size)
        worker = lab.worker(max_bytes=budget)
        async with worker as browser:
            context = await browser.new_context(accept_downloads=True)
            page = await context.new_page()
            async with page.expect_download() as started:
                # A navigation that becomes a download raises; the download is what is measured.
                with contextlib.suppress(Error):
                    await page.goto(f"{ALLOWED_URL}/big.bin")
            download = await started.value
            failure = await download.failure()
            downloads = sorted(path.name for path in (worker.directory / "downloads").iterdir())
            await context.close()
        return {
            "failure": failure,
            "refusals": {(r.host, r.reason) for r in lab.log.refusals},
            "downloads": downloads,
        }

    result = in_lab(scenario)
    assert result["failure"] == "canceled"
    assert ("allowed.test", "the byte budget is exhausted") in result["refusals"]
    assert result["downloads"] == []
