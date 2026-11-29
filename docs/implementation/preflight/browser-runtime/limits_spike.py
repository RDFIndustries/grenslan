"""Disposable preflight spike B5: page, download, screenshot and runaway limits.

Not Grenslan service code or conformance evidence. Same setting as B4 (its
own namespaces, local fixtures, the browser egress proxy, one confined
worker per scenario group). Each scenario records elapsed time and outcome,
and every worker is checked for leftover processes and files.

Memory: run.sh starts the container with a 4 GiB memory limit and no swap,
only as a safety net for the host. A memory scenario passes only if a
per-worker bound stops the page while the spike process and a sibling
process keep running and the worker's processes stay well under the
container limit; otherwise it is reported BLOCKED with the measurements.
After each memory run the fixture server and the worker's egress proxy,
both in the spike process, must still accept connections.
``--memory-control`` runs the unbounded page alone, to record what the
container limit by itself does.

Usage (through run.sh): python limits_spike.py [--memory-control]
"""

from __future__ import annotations

import json
import socket
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import anyio
import netns_fixtures
from boundary_fixtures import destination, policy
from outbound_fixtures import StaticResolver, fixture_server
from playwright.async_api import Browser
from tls_fixtures import make_tls_material

from browser_proxy import BrowserProxy
from egress_spike import PROXY_ARGS, with_worker
from worker import browser_processes, enter_outer_namespace

MIB = 1024 * 1024
SCREENSHOT_CAP = (1280, 16384)
DOWNLOAD_CAP = 10 * MIB
DOWNLOAD_SIZE = 50 * MIB
MEMORY_SECONDS = 60
HEAP_FLAG = "--js-flags=--max-old-space-size=512"
RLIMIT_DATA = 2 * 1024 * MIB


def tree_rss_mib() -> int:
    total = 0
    for process in browser_processes():
        try:
            for line in Path(f"/proc/{process.pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1])
        except OSError:
            pass
    return total // 1024


def png_size(data: bytes) -> tuple[int, int]:
    width, height = struct.unpack(">II", data[16:24])
    return width, height


async def timed(coro: Any) -> tuple[float, str]:
    started = time.monotonic()
    try:
        outcome = await coro
        result = "ok" if outcome is None else str(outcome)
    except Exception as error:  # the failure is the measurement
        result = f"{type(error).__name__}: {str(error).splitlines()[0][:200]}"
    return round(time.monotonic() - started, 2), result


def answers(address: str | tuple[str, int]) -> bool:
    """Whether a listener still accepts a connection (a Unix socket path or a TCP address)."""
    family = socket.AF_UNIX if isinstance(address, str) else socket.AF_INET
    with socket.socket(family) as probe:
        probe.settimeout(3)
        try:
            probe.connect(address)
        except OSError:
            return False
    return True


async def memory_run(browser: Browser, url: str, services: dict[str, str | tuple[str, int]]) -> dict[str, Any]:
    sibling = subprocess.Popen(["sleep", "600"])
    page = await browser.new_page()
    crashed: list[float] = []
    started = time.monotonic()
    page.on("crash", lambda _: crashed.append(round(time.monotonic() - started, 2)))
    await page.goto(url)
    peak = 0
    while time.monotonic() - started < MEMORY_SECONDS and not crashed:
        peak = max(peak, tree_rss_mib())
        await anyio.sleep(0.5)
    alive = sibling.poll() is None
    sibling.kill()
    with_page = {"renderer_crashed_after_s": crashed[0] if crashed else None, "peak_tree_rss_mib": peak,
                 "sibling_alive": alive,
                 "services_answering": {name: await anyio.to_thread.run_sync(answers, address)
                                        for name, address in services.items()}}
    with_page["close"] = (await timed(page.close()))[1]
    return with_page


async def measure(work: Path, memory_control: bool) -> dict[str, Any]:
    (work / "tls").mkdir()
    tls = make_tls_material(work / "tls", hostnames=("allowed.test",))
    results: dict[str, Any] = {}
    with ExitStack() as stack:
        server = stack.enter_context(fixture_server(tls))
        html = [("Content-Type", "text/html; charset=utf-8")]
        for name in ("large.html", "loop.html", "memory-heap.html", "memory-buffers.html"):
            server.routes.responses[f"/{name}"] = (200, html, (Path(__file__).parent / "fixtures" / name).read_bytes())
        server.routes.responses["/never"] = (200, html, b"<p>" + b"x" * 4096)
        server.routes.slow["/never"] = (0.0, 0.5)
        server.routes.responses["/big.bin"] = (200, [("Content-Type", "application/octet-stream"),
                                                     ("Content-Disposition", "attachment; filename=big.bin")],
                                               bytes(DOWNLOAD_SIZE))
        resolver = StaticResolver({"allowed.test": ["127.0.0.1"]})
        scope = policy(destination("allowed.test", server.port, private=True))
        base = f"https://allowed.test:{server.port}"

        services: dict[str, str | tuple[str, int]] = {"fixture_server": ("127.0.0.1", server.port)}

        async def with_proxy(max_bytes: int, args: list[str], body: Any, rlimit: int | None = None) -> dict[str, Any]:
            proxy = BrowserProxy(scope, resolver, max_bytes=max_bytes)
            path = Path(tempfile.mkdtemp(dir=work)) / "egress.sock"
            services["egress_proxy"] = str(path)
            async with anyio.create_task_group() as tasks:
                await tasks.start(proxy.serve, path)
                outcome = await with_worker(path, [tls.ca_file], args, body, rlimit_data=rlimit)
                tasks.cancel_scope.cancel()
            outcome["proxy_refusals"] = [vars(e) for e in proxy.log if e.kind == "refused"]
            return outcome

        if memory_control:
            async def unbounded(browser: Browser) -> dict[str, Any]:
                return await memory_run(browser, f"{base}/memory-heap.html", services)
            results["memory_control_container_limit_only"] = await with_proxy(1 << 40, PROXY_ARGS, unbounded)
            return results

        async def ordinary(browser: Browser) -> dict[str, Any]:
            out: dict[str, Any] = {}
            page = await browser.new_page()
            out["navigation_timeout"] = await timed(page.goto(f"{base}/never", timeout=5000))
            await page.close()
            page = await browser.new_page(viewport={"width": 1280, "height": 720})
            await page.goto(f"{base}/large.html")
            height = await page.evaluate("document.documentElement.scrollHeight")
            clip = {"x": 0, "y": 0, "width": SCREENSHOT_CAP[0], "height": min(height, SCREENSHOT_CAP[1])}
            image = await page.screenshot(full_page=True, clip=clip)
            out["screenshot_pixels"] = {"page_height": height, "png_size": png_size(image), "cap": SCREENSHOT_CAP,
                                        "within_cap": all(a <= b for a, b in zip(png_size(image), SCREENSHOT_CAP))}
            await page.close()
            page = await browser.new_page()
            out["infinite_loop_goto"] = await timed(page.goto(f"{base}/loop.html", timeout=5000))
            out["infinite_loop_page_close"] = await timed(page.close())
            return out

        async def download(browser: Browser) -> dict[str, Any]:
            context = await browser.new_context(accept_downloads=True)
            page = await context.new_page()
            out: dict[str, Any] = {}
            async with page.expect_download(timeout=30000) as info:
                try:
                    await page.goto(f"{base}/big.bin")
                except Exception as error:  # navigating to a download raises; the download object is what matters
                    out["goto"] = str(error).splitlines()[0][:120]
            item = await info.value
            out["failure"] = await item.failure()
            out["completed_path"] = None if out["failure"] else str(await item.path())
            await context.close()
            return out

        results["ordinary"] = await with_proxy(256 * MIB, PROXY_ARGS, ordinary)
        results["download_cap"] = await with_proxy(DOWNLOAD_CAP, PROXY_ARGS, download)
        for bound, args, rlimit in (("js_heap_flag", [*PROXY_ARGS, HEAP_FLAG], None),
                                    ("rlimit_data", PROXY_ARGS, RLIMIT_DATA)):
            for page_name in ("memory-heap.html", "memory-buffers.html"):
                async def run_memory(browser: Browser, url: str = f"{base}/{page_name}") -> dict[str, Any]:
                    return await memory_run(browser, url, services)
                results[f"memory_{bound}_{page_name.removesuffix('.html')}"] = await with_proxy(
                    256 * MIB, args, run_memory, rlimit)
    return results


def main() -> dict[str, Any]:
    from grenslan.searxng.confine import require_loopback_only

    enter_outer_namespace([])
    require_loopback_only()
    netns_fixtures._in_namespace = True
    with tempfile.TemporaryDirectory(prefix="grenslan-b5-") as work:
        return anyio.run(measure, Path(work), "--memory-control" in sys.argv[1:])


if __name__ == "__main__":
    print(json.dumps(main(), indent=2, default=str))
