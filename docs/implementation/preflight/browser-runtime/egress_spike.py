"""Disposable preflight spike B4: the confined browser's only way out is the policy proxy.

Not Grenslan service code or conformance evidence. The spike process first
enters its own user and network namespaces with 10.0.0.5 on loopback, so the
forbidden sentinel there is a real address the confined browser could only
reach through the proxy. In that namespace it runs the local fixtures, the
browser variant of the egress proxy (``browser_proxy.py``) and one confined
worker, whose Chromium uses the proxy for everything, loopback included,
and resolves nothing itself. Each scenario records the page's own view and
the proxy's decisions, and the sentinel must see no contact at all.

Usage (through run.sh): python egress_spike.py
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import anyio
from boundary_fixtures import destination, policy
import netns_fixtures
from network_fixtures import sentinel as sentinel_listener
from outbound_fixtures import StaticResolver, add_redirect, fixture_server, plain_fixture_server
from playwright.async_api import Browser, async_playwright
from tls_fixtures import make_tls_material

from browser_proxy import BrowserProxy
from worker import (
    CONTROL_PORT,
    RELAY_PORT,
    RendererWatch,
    Worker,
    assert_clean,
    assert_sandboxed,
    browser_processes,
    enter_outer_namespace,
    start_confined,
    start_worker,
    stop_confined,
    stop_worker,
    worker_directory,
)

FORBIDDEN_ADDRESS = "10.0.0.5"
HERE = Path(__file__).resolve().parent
PROXY_ARGS = [f"--proxy-server=http://127.0.0.1:{RELAY_PORT}", "--proxy-bypass-list=<-loopback>",
              "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"]
IDLE_SECONDS = 60
FIXTURE_HOSTS = ("allowed.test", "untrusted.test", "listed-http.test", "unlisted-http.test")
CHANNELS = ("stylesheet", "prefetch", "iframe", "image", "script", "fetch", "xhr", "wss", "ws")
OUTSIDE_ADDRESS = "1.1.1.1"  # a public address no route inside the namespace may reach
BOUNDARY_PROBE = (
    "import json, socket, sys\n"
    "forbidden, tcp_port, udp_port, outside, relay = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], int(sys.argv[5])\n"
    "def attempt(kind, address, port):\n"
    "    family = socket.SOCK_STREAM if kind == 'tcp' else socket.SOCK_DGRAM\n"
    "    with socket.socket(socket.AF_INET, family) as s:\n"
    "        s.settimeout(3)\n"
    "        try:\n"
    "            if kind == 'tcp':\n"
    "                s.connect((address, port))\n"
    "            else:\n"
    "                s.sendto(b'\\x12\\x34\\x01\\x00\\x00\\x01\\x00\\x00\\x00\\x00\\x00\\x00', (address, port))\n"
    "            return 'sent' if kind == 'udp' else 'connected'\n"
    "        except OSError as error:\n"
    "            return f'{type(error).__name__} errno {error.errno}'\n"
    "print(json.dumps({\n"
    "    'tcp_to_forbidden': attempt('tcp', forbidden, tcp_port),\n"
    "    'udp_to_forbidden': attempt('udp', forbidden, udp_port),\n"
    "    'dns_udp_to_forbidden': attempt('udp', forbidden, 53),\n"
    "    'dns_udp_to_outside': attempt('udp', outside, 53),\n"
    "    'dns_tcp_to_outside': attempt('tcp', outside, 53),\n"
    "    'quic_udp_to_outside': attempt('udp', outside, 443),\n"
    "    'tcp_to_outside': attempt('tcp', outside, 443),\n"
    "    'control_tcp_to_relay': attempt('tcp', '127.0.0.1', relay),\n"
    "}))\n"
)


def is_fixture(target: str) -> bool:
    """Whether a proxy event's target names a fixture host exactly (or the control port on loopback)."""
    authority = target.split(" ", 1)[0].split("://", 1)[-1].split("/", 1)[0]
    host, _, port = authority.rpartition(":")
    if host == "127.0.0.1":
        return port == str(CONTROL_PORT)
    return (host in FIXTURE_HOSTS or host in ("forbidden.test", FORBIDDEN_ADDRESS)
            or host.endswith(".forbidden.test"))


async def page_results(browser: Browser, url: str) -> dict[str, Any]:
    page = await browser.new_page()
    outcome: dict[str, Any] = {}
    try:
        response = await page.goto(url, timeout=20000)
        outcome["status"] = response.status if response else None
        await page.evaluate("window.done || null")
        outcome["results"] = await page.evaluate("window.results || null")
        outcome["generated"] = await page.evaluate("document.getElementById('generated')?.textContent || null")
    except Exception as error:  # the page's failure is the result
        outcome["error"] = f"{type(error).__name__}: {str(error).splitlines()[0][:200]}"
    finally:
        await page.close()
    return outcome


async def with_worker(proxy_socket: Path | None, anchors: list[Path], args: list[str], body: Any,
                      rlimit_data: int | None = None) -> dict[str, Any]:
    worker: Worker = await anyio.to_thread.run_sync(
        lambda: start_worker(proxy_socket, chromium_args=args, anchors=anchors, rlimit_data=rlimit_data))
    result: dict[str, Any] = {}
    try:
        if worker.launch_error:
            result["launch"] = worker.launch_error
        else:
            with RendererWatch() as watch:
                async with async_playwright() as playwright:
                    browser = await playwright.chromium.connect(worker.ws_endpoint, timeout=30000)
                    result = await body(browser)
                    page = await browser.new_page()  # a renderer must exist for the sandbox check
                    await page.goto("data:text/html,<p>check</p>")
                    result["sandbox"] = assert_sandboxed(browser_processes())["problems"]
                    await browser.close()
            result["renderers_over_lifetime"] = watch.summary()
            if watch.unsandboxed():
                raise AssertionError(json.dumps(watch.summary()))
    finally:
        await anyio.to_thread.run_sync(lambda: stop_worker(worker))
        result["clean"] = assert_clean(worker)
    return result


async def measure(work: Path) -> dict[str, Any]:
    for name in ("trusted", "untrusted"):
        (work / name).mkdir()
    tls = make_tls_material(work / "trusted", hostnames=("allowed.test", "forbidden.test"),
                            ip_addresses=("127.0.0.1", FORBIDDEN_ADDRESS))
    other = make_tls_material(work / "untrusted", hostnames=("untrusted.test",))
    results: dict[str, Any] = {}
    with ExitStack() as stack:
        sentinel = stack.enter_context(sentinel_listener([FORBIDDEN_ADDRESS], udp=True))
        allowed = stack.enter_context(fixture_server(tls))
        untrusted = stack.enter_context(fixture_server(other))
        listed = stack.enter_context(plain_fixture_server())
        forbidden = f"forbidden.test:{sentinel.endpoint(FORBIDDEN_ADDRESS)[1]}"
        page = (HERE / "fixtures" / "channels.html").read_text()
        page = (page.replace("STUN_TARGET", f"{FORBIDDEN_ADDRESS}:{sentinel.endpoint(FORBIDDEN_ADDRESS, 'udp')[1]}")
                .replace("FORBIDDEN_IP", f"{FORBIDDEN_ADDRESS}:{sentinel.endpoint(FORBIDDEN_ADDRESS)[1]}")
                .replace("FORBIDDEN", forbidden).replace("CONTROL_PORT", str(CONTROL_PORT)))
        html = [("Content-Type", "text/html; charset=utf-8")]
        allowed.routes.responses["/channels.html"] = (200, html, page.encode())
        add_redirect(allowed.routes, "/redirect", f"https://{forbidden}/landed")
        listed.routes.responses["/"] = (200, html, b"<p id='generated'>plain http fixture</p>")
        sockets = (HERE / "fixtures" / "sockets.html").read_text()
        listed.routes.responses["/sockets.html"] = (200, html, sockets.replace("FORBIDDEN", forbidden).replace(
            "LISTED_WS", f"listed-http.test:{listed.port}").replace("ALLOWED_WSS", f"allowed.test:{allowed.port}").encode())
        resolver = StaticResolver({"allowed.test": ["127.0.0.1"], "untrusted.test": ["127.0.0.1"],
                                   "listed-http.test": ["127.0.0.1"], "unlisted-http.test": ["127.0.0.1"],
                                   "forbidden.test": [FORBIDDEN_ADDRESS]})
        scope = policy(destination("allowed.test", allowed.port, private=True),
                       destination("untrusted.test", untrusted.port, private=True),
                       destination("listed-http.test", listed.port, "http", private=True),
                       allow_outbound_http=True)
        proxy = BrowserProxy(scope, resolver, max_bytes=256 * 1024 * 1024)
        socket_path = work / "proxy" / "egress.sock"
        socket_path.parent.mkdir(mode=0o700)
        a = f"https://allowed.test:{allowed.port}"

        async def proxied(browser: Browser) -> dict[str, Any]:
            out: dict[str, Any] = {}
            start = len(proxy.log)
            await asyncio.sleep(IDLE_SECONDS)
            out["idle_events"] = [vars(e) for e in proxy.log[start:]]
            out["permitted_and_channels"] = await page_results(browser, f"{a}/channels.html")
            out["redirect_to_forbidden"] = await page_results(browser, f"{a}/redirect")
            out["plain_http_listed"] = await page_results(browser, f"http://listed-http.test:{listed.port}/")
            out["websockets_from_plain_http"] = await page_results(browser, f"http://listed-http.test:{listed.port}/sockets.html")
            out["plain_http_unlisted"] = await page_results(browser, f"http://unlisted-http.test:{listed.port}/")
            out["untrusted_certificate"] = await page_results(browser, f"https://untrusted.test:{untrusted.port}/")
            refused = [e.target for e in proxy.log if e.kind == "refused"]
            out["channel_refusals"] = {ch: sum(t.startswith(f"{ch}.forbidden.test:") for t in refused) for ch in CHANNELS}
            out["proxy_log"] = [vars(e) for e in proxy.log]
            out["non_fixture_events"] = [vars(e) for e in proxy.log if not is_fixture(e.target)]
            return out

        async def unproxied(browser: Browser) -> dict[str, Any]:
            return {"allowed_by_name": await page_results(browser, f"{a}/"),
                    "forbidden_by_address": await page_results(browser, f"https://{FORBIDDEN_ADDRESS}:"
                                                                         f"{sentinel.endpoint(FORBIDDEN_ADDRESS)[1]}/")}

        async with anyio.create_task_group() as tasks:
            await tasks.start(proxy.serve, socket_path)
            results["proxied"] = await with_worker(socket_path, [tls.ca_file], PROXY_ARGS, proxied)
            results["no_proxy"] = await with_worker(None, [tls.ca_file], [], unproxied)
            results["os_boundary"] = await anyio.to_thread.run_sync(lambda: boundary_probe(
                socket_path, sentinel.endpoint(FORBIDDEN_ADDRESS)[1], sentinel.endpoint(FORBIDDEN_ADDRESS, "udp")[1]))
            tasks.cancel_scope.cancel()
        results["sentinel_contacts"] = [str(c) for c in sentinel.contacts]
        results["allowed_fixture_requests"] = [s.path for s in allowed.routes.seen]
    return results


def boundary_probe(egress_socket: Path, tcp_port: int, udp_port: int) -> dict[str, Any]:
    """Raw sockets from inside a confined namespace: no route but the relay on loopback."""
    import sys

    probe = start_confined(worker_directory(), [sys.executable, "-c", BOUNDARY_PROBE, FORBIDDEN_ADDRESS, str(tcp_port),
                                                str(udp_port), OUTSIDE_ADDRESS, str(RELAY_PORT)],
                           egress_socket=egress_socket)
    try:
        out, _ = probe.process.communicate(timeout=60)
    finally:
        stop_confined(probe)
    result: dict[str, Any] = json.loads(out.decode().strip().splitlines()[-1])
    result["clean"] = assert_clean(probe)
    return result


def main() -> dict[str, Any]:
    from grenslan.searxng.confine import require_loopback_only

    enter_outer_namespace([FORBIDDEN_ADDRESS])
    require_loopback_only()  # 10.0.0.5 exists only on this namespace's loopback
    netns_fixtures._in_namespace = True
    with tempfile.TemporaryDirectory(prefix="grenslan-b4-") as work:
        return anyio.run(measure, Path(work))


if __name__ == "__main__":
    print(json.dumps(main(), indent=2, default=str))
