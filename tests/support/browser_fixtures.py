"""Detection of the pinned headless browser used by ``browser``-marked tests.

The release image installs the browser, and the browser test image is built on it
(``docker/Dockerfile``, ``docker/Dockerfile.browser-test``, ``scripts/browser-gates.sh``).
A test run is allowed to launch it only when Playwright is importable and the executable
the browser manifest names is byte-for-byte the build the manifest pins.

``as_test_user`` serves the tests that start a worker inside a namespace from
``netns_fixtures``: Chromium refuses a sandboxed launch as user 0, so the body
first moves into a nested user namespace that maps the test's own user back.

The rest serves those tests too: ``refusal_log`` collects the browser egress
proxy's refusals, ``page_outcome`` and ``navigation_error`` drive a page with
the ``ATTEMPT`` script helpers, ``run_probe`` runs a command that prints a JSON
result and ``live_browsers`` lists running browser processes.

``HostedWorker`` serves the tests that need a ``Browser`` or the controller's
own state: its browser server is confined as every worker's is, but its
controller host runs in the test process, connected to the service's side by
a socket pair, so the test can reach the browser and the host's controller.
Every other browser test runs the host confined, as production does.

``add_download_routes`` serves the downloads lab: files served as attachments
(fixed, generated, slow, dropped, redirected, a script) and the
``/downloads`` page whose controls start them in the ways a page can.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import logging
import os
import re
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from outbound_fixtures import Generated, Routes, add_redirect
from playwright.async_api import Browser, Error, Playwright, Response, async_playwright

from grenslan.browser import worker as worker_module
from grenslan.browser.controller import PlaywrightController, native_identity
from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.host import ControllerHost
from grenslan.browser.protocol import WorkerConnection, read_frame
from grenslan.browser.provider import MANIFEST
from grenslan.browser.remote import RemoteController
from grenslan.browser.sandbox import BROWSER_EXECUTABLE
from grenslan.browser.worker import CLOSE_SECONDS, BrowserWorker, WorkerSettings, playwright_driver
from grenslan.network.backend import Resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import InputResource, StagedResource

# The browser the release image installs, as the browser manifest names it.
_BINARY = next(
    entry for entry in json.loads(MANIFEST.read_text(encoding="utf-8"))["files"] if entry["role"] == "binary"
)
CHROMIUM_SHA256: str = _BINARY["sha256"]


def browser_executable() -> Path:
    """The browser's path, as the browser manifest names it."""
    return Path(_BINARY["path"])


def browser_runtime_available() -> bool:
    """True when Playwright is importable and the pinned browser executable is installed."""
    if importlib.util.find_spec("playwright") is None:
        return False
    executable = browser_executable()
    if not executable.is_file():
        return False
    digest = hashlib.sha256()
    with executable.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest() == CHROMIUM_SHA256


def as_test_user(uid: int, gid: int) -> None:
    """Enter a nested user namespace in which this process is ``uid``:``gid`` again, not user 0."""
    os.unshare(os.CLONE_NEWUSER)
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} 0 1"), ("gid_map", f"{gid} 0 1")):
        with open(f"/proc/self/{name}", "w") as handle:
            handle.write(text)


REFUSAL_WAIT_SECONDS = 10.0
PAGE_SECONDS = 8.0
PROXY_LOGGER = "grenslan.network.browser_proxy"
REFUSAL = re.compile(
    r"browser egress refused worker=(?P<worker>\S+) scheme=(?P<scheme>\S+) host=(?P<host>\S+) "
    r"port=(?P<port>\d+) reason=(?P<reason>.*)"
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


@contextmanager
def refusal_log() -> Iterator[RefusalLog]:
    """Collect the browser proxy's refusals while the block runs."""
    handler = RefusalLog()
    logger = logging.getLogger(PROXY_LOGGER)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)


async def page_outcome(browser: Browser, url: str) -> dict[str, Any]:
    """Open ``url`` and return its status, title and ``window.results`` once ``window.done`` settles.

    A browser with error pages of its own shows one in place of an error response that has no body, and reports the
    navigation as failed; the outcome is then that response's status, with no title and no results.
    """
    page = await browser.new_page()
    statuses: list[int] = []

    def responded(received: Response) -> None:
        if received.frame == page.main_frame and received.request.is_navigation_request():
            statuses.append(received.status)

    page.on("response", responded)
    try:
        try:
            response = await page.goto(url)
        except Error:
            if not statuses or statuses[-1] < 400:
                raise
            return {"status": statuses[-1], "title": "", "results": None}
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


async def run_probe(command: list[str]) -> dict[str, Any]:
    """Run a probe command and return the JSON object it prints last."""
    completed = await asyncio.to_thread(
        subprocess.run, command, capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def live_browsers() -> list[int]:
    """PIDs of running (not zombie) processes of the headless browser executable, anywhere."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if not entry.name.isdigit() or BROWSER_EXECUTABLE.encode() not in (entry / "cmdline").read_bytes():
                continue
            if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                found.append(int(entry.name))
        except OSError:
            continue
    return found


class CollectingResources:
    """A ``ResourceAccess`` that keeps what is staged as ``(media_type, bytes)``, one entry per stage."""

    def __init__(self) -> None:
        self.staged: list[tuple[str, bytes]] = []

    def read(self, resource: InputResource) -> AsyncIterator[bytes]:
        raise PermissionError("the collecting resources have no input resources")

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> StagedResource:
        data = b"".join([chunk async for chunk in chunks])
        self.staged.append((media_type, data))
        return StagedResource(f"staged_{len(self.staged)}", media_type, len(data), hashlib.sha256(data).hexdigest())


def png_size(data: bytes) -> tuple[int, int]:
    """The width and height in a PNG's IHDR chunk."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def renderer_crashed(controller: Any, handle: str) -> bool:
    """Whether the handle's page reported, through Playwright's ``crash`` event, that its renderer crashed."""
    crashed = controller._crashes.get(handle)
    return crashed is not None and crashed.is_set()


def browser_connected(controller: Any, handle: str) -> bool:
    """Whether the browser holding the handle's context is still connected."""
    browser = controller.context(handle).browser
    return browser is not None and bool(browser.is_connected())


# The downloads lab.

REPORT = b"%PDF-1.4\n% a fixed download fixture\n" + bytes(range(256)) * 16 + b"\n%%EOF\n"
SCRIPT = b'#!/bin/sh\n# A download fixture: it would leave a marker if it were ever run.\ntouch "$HOME/ran"\n'
SLOW_BYTES = 64
SLOW_INTERVAL_S = 0.5
DROPPED_BYTES = 512 * 1024
BLOCK = 64 * 1024
CSV_EXPORT = "id,name\n1,alpha\n2,beta\n"
DATA_EXPORT = "id,name\n3,gamma\n"
# The data: URL the page's export button downloads.
DATA_EXPORT_URL = "data:text/csv;charset=utf-8,id%2Cname%0A3%2Cgamma%0A"
NINE = 9
LATE_MS = 2000


def _attachment(media_type: str, filename: str) -> list[tuple[str, str]]:
    return [("Content-Type", media_type), ("Content-Disposition", f'attachment; filename="{filename}"')]


def generated_block(seed: int, index: int) -> bytes:
    """Block ``index`` of the generated file ``seed``: a function of the two only, so any offset can be checked."""
    return hashlib.sha256(f"{seed}:{index}".encode()).digest() * (BLOCK // 32)


def generated_chunks(size: int, seed: int = 0) -> Iterator[bytes]:
    """The ``size`` bytes of the generated file ``seed``, a block at a time."""
    index = 0
    while size > 0:
        block = generated_block(seed, index)[:size]
        yield block
        size -= len(block)
        index += 1


def generated_digest(size: int, seed: int = 0) -> str:
    """The SHA-256 of the generated file ``seed`` of ``size`` bytes, computed independently of any download."""
    digest = hashlib.sha256()
    for chunk in generated_chunks(size, seed):
        digest.update(chunk)
    return digest.hexdigest()


def generated_url(size: int, seed: int = 0) -> str:
    """The lab path of the generated file ``seed`` of ``size`` bytes."""
    return f"/download/large?bytes={size}&seed={seed}"


def _large(path: str) -> Generated:
    query = parse_qs(urlsplit(path).query)
    size, seed = int(query["bytes"][0]), int(query.get("seed", ["0"])[0])
    return 200, _attachment("application/octet-stream", f"large-{seed}.bin"), size, generated_chunks(size, seed)


DOWNLOADS_PAGE = f"""<!doctype html><title>downloads</title><body>
<button onclick="location.href = '/download/report.pdf'">Report</button>
<button onclick="location.href = '/download/redirect'">Redirected</button>
<a href="/download/redirect" download>Redirected link</a>
<a href="/download/redirect-private" download>Refused</a>
<a href="/download/report.pdf" target="_blank">New tab</a>
<button onclick="window.open('/download/report.pdf')">Window</button>
<button onclick="exportCsv()">Export CSV</button>
<button onclick="fetchAs('{DATA_EXPORT_URL}', 'data.csv')">Export data</button>
<button onclick="fetchAs('/download/report.pdf'); fetchAs('/download/report.pdf')">Twice</button>
<button onclick="nine()">Nine</button>
<button onclick="setTimeout(() => fetchAs('/download/report.pdf'), {LATE_MS})">Later</button>
<button onclick="location.href = '/download/run.sh'">Script</button>
<a href="/download/slow" download>Slow</a>
<a href="/download/drop" download>Drop</a>
<button onclick="sized()">Sized</button>
<button onclick="sized(); sized(1)">Pair</button>
<script>
function fetchAs(href, name) {{
  const a = document.createElement('a');
  a.href = href;
  a.download = name || '';
  document.body.appendChild(a);
  a.click();
  a.remove();
}}
function exportCsv() {{
  const blob = new Blob([{json.dumps(CSV_EXPORT)}], {{type: 'text/csv'}});
  fetchAs(URL.createObjectURL(blob), 'export.csv');
}}
function nine() {{
  for (let i = 0; i < {NINE}; i++) fetchAs('/download/large?bytes=1024&seed=' + i);
}}
function sized(seed) {{
  const size = new URLSearchParams(location.search).get('bytes') || '1024';
  fetchAs('/download/large?bytes=' + size + '&seed=' + (seed || 0));
}}
</script></body>
""".encode()


def add_download_routes(routes: Routes, refused_url: str) -> None:
    """Serve the downloads lab on ``routes``; ``/download/redirect-private`` redirects to ``refused_url``.

    ``/downloads`` (any query) is the page; its ``bytes`` query sets the size of the files ``Sized`` and ``Pair``
    download.
    """
    routes.responses["/download/report.pdf"] = (200, _attachment("application/pdf", "report.pdf"), REPORT)
    routes.responses["/download/run.sh"] = (200, _attachment("application/x-sh", "run.sh"), SCRIPT)
    # Not a type Chromium sniffs, so the download starts at the headers, not after the first 512 bytes.
    slow = [*_attachment("application/zip", "slow.zip"), ("X-Content-Type-Options", "nosniff")]
    routes.responses["/download/slow"] = (200, slow, b"s" * SLOW_BYTES)
    routes.slow["/download/slow"] = (0.0, SLOW_INTERVAL_S)
    routes.responses["/download/drop"] = (
        200,
        _attachment("application/octet-stream", "drop.bin"),
        b"".join(generated_chunks(DROPPED_BYTES, seed=99)),
    )
    routes.truncated.add("/download/drop")
    add_redirect(routes, "/download/redirect", "/download/report.pdf")
    add_redirect(routes, "/download/redirect-private", refused_url)
    routes.generated["/download/large"] = _large
    page = [("Content-Type", "text/html; charset=utf-8")]
    routes.generated["/downloads"] = lambda path: (200, page, len(DOWNLOADS_PAGE), [DOWNLOADS_PAGE])


# The controller host in the test process.


class HostedWorker(BrowserWorker):
    """A worker whose browser server is confined but whose controller host runs in the test process.

    ``async with`` gives the connected ``Browser``; ``controller`` is the
    host's controller once the service has configured it.
    """

    def __init__(self, settings: WorkerSettings, policy: NetworkPolicy, *, resolver: Resolver) -> None:
        super().__init__(settings, policy, resolver=resolver)
        self._client: Playwright | None = None
        self._browser: Browser | None = None
        self.host: ControllerHost | None = None
        self._serving: asyncio.Task[None] | None = None
        self._host_writer: asyncio.StreamWriter | None = None

    async def __aenter__(self) -> Browser:  # type: ignore[override]
        await self.start()
        return self.browser

    @property
    def browser(self) -> Browser:
        assert self._browser is not None, "the worker has not started"
        return self._browser

    @property
    def controller(self) -> PlaywrightController:
        assert self.host is not None, "the worker has not started"
        assert self.host._controller is not None, "the host is not configured"
        controller: PlaywrightController = self.host._controller
        return controller

    def _confined_command(self) -> list[str]:
        # The bare browser server, as the confined host would start it; read at call time, so a test may replace it.
        return [str(playwright_driver() / "node"), str(worker_module.LAUNCH_SERVER)]

    def confinement_arguments(self) -> list[str]:
        arguments = super().confinement_arguments()
        server = worker_module.LAUNCH_SERVER.parent
        bound = [Path(arguments[i + 1]) for i, item in enumerate(arguments) if item == "--bind-ro"]
        if not any(server.is_relative_to(path) for path in bound):
            arguments += ["--bind-ro", str(server)]
        return arguments

    def _host_options(self, deadline: float) -> dict[str, object]:
        # The bare browser server listens on the control port that control.sock relays to.
        return {**self._launch_options(deadline), "port": self._control_port}

    async def _connect(self, deadline: float) -> WorkerConnection:
        # Each step is bounded by the startup timeout, as the confined host's are by the wait for its ready line.
        self._client = await self._before_deadline(deadline, async_playwright().start(), "Playwright client")
        endpoint = f"ws+unix://{self.directory / 'control.sock'}:{self._ws_path}"
        browser = await self._before_deadline(deadline, self._client.chromium.connect(endpoint), "connection")
        self._browser = browser
        # The renderer the sandbox check looks for, closed once the service configures the host.
        self_test = await self._before_deadline(deadline, browser.new_page(), "self-test page")
        host_socket, service_socket = socket.socketpair()
        host_reader, host_writer = await asyncio.open_connection(sock=host_socket)
        self._host_writer = host_writer

        def close_self_test() -> None:
            asyncio.get_running_loop().create_task(self_test.close())

        # As the confined host does: report the browser's own identity when asked, and pass on a known one.
        reported = None
        if self._settings.report_identity:
            reported = await self._before_deadline(deadline, native_identity(browser), "identity report")
        self.host = ControllerHost(
            browser,
            self.downloads_directory,
            browser.version,
            on_configured=close_self_test,
            reported_identity=reported,
            native_identity=self._settings.native_identity,
        )
        self._serving = asyncio.create_task(self.host.serve(host_reader, host_writer))
        # A browser that disconnects ends the host's side, as the confined host exits.
        browser.on("disconnected", lambda _browser: host_writer.close())
        reader, writer = await asyncio.open_connection(sock=service_socket)
        hello = await read_frame(reader, deadline)
        self._connection = WorkerConnection(reader, writer, str(hello["browser_version"]), hello.get("native_identity"))
        return self._connection

    async def _stop(self) -> None:
        try:
            if self._host_writer is not None:
                self._host_writer.close()
            serving, self._serving = self._serving, None
            if serving is not None:
                serving.cancel()
                with contextlib.suppress(BaseException):
                    await serving
            browser, self._browser = self._browser, None
            if browser is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(browser.close(), CLOSE_SECONDS)
            client, self._client = self._client, None
            if client is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(client.stop(), CLOSE_SECONDS)
        finally:
            await super()._stop()


def hosted_worker(settings: WorkerSettings, policy: NetworkPolicy, resolver: Resolver) -> HostedWorker:
    """An engine's worker factory for ``HostedWorker``."""
    return HostedWorker(settings, policy, resolver=resolver)


def hosted_controller(engine: ChromiumEngine, handle: str) -> PlaywrightController:
    """The controller of the in-process host serving ``handle`` of an engine built with ``hosted_worker``."""
    worker = engine._sessions[handle].worker
    assert isinstance(worker, HostedWorker)
    return worker.controller


class HostedSide:
    """A provider's controller as a test sees it when its engine's workers are ``HostedWorker``s.

    The calls the provider makes go through ``remote``, over the protocol, as
    they do in production. Anything else a test reads is the page-side state
    of the controller in the host serving a handle: a mapping keyed by handle
    (``_pages``, ``_elements`` and the like) is looked up in that handle's
    host, and any other value is the first configured host's.
    """

    def __init__(self, remote: RemoteController, engine: ChromiumEngine) -> None:
        self.remote = remote
        self._engine = engine
        self.navigate = remote.navigate
        self.observe = remote.observe
        self.interact = remote.interact
        self.screenshot = remote.screenshot

    def hosted(self, handle: str) -> PlaywrightController:
        return hosted_controller(self._engine, handle)

    def _hosts(self) -> list[PlaywrightController]:
        found = []
        for session in self._engine._sessions.values():
            worker = session.worker
            if isinstance(worker, HostedWorker) and worker.host is not None and worker.host._controller is not None:
                found.append(worker.controller)
        return found

    def context(self, handle: str) -> Any:
        return self.hosted(handle).context(handle)

    async def page(self, handle: str) -> Any:
        """A new page of the handle's context that presents the session's identity before it loads anything."""
        hosted = self.hosted(handle)
        page = await hosted.context(handle).new_page()
        await hosted.present_identity(handle, page)
        return page

    def refusals(self, handle: str) -> Any:
        return self.hosted(handle).refusals(handle)

    @property
    def _releases(self) -> list[Any]:
        return [release for host in self._hosts() for release in host._releases]

    def __getattr__(self, name: str) -> Any:
        hosts = self._hosts()
        assert hosts, f"no configured host to read {name} from"
        value = getattr(hosts[0], name)
        if isinstance(value, dict):
            return _ByHandle(lambda handle: getattr(self.hosted(handle), name)[handle], name, self)
        return value


@dataclass(frozen=True)
class _ByHandle:
    """A controller's per-handle mapping, read from the host serving each handle."""

    read: Any
    name: str
    side: HostedSide

    def __getitem__(self, handle: str) -> Any:
        return self.read(handle)

    def __contains__(self, handle: object) -> bool:
        if not isinstance(handle, str) or handle not in self.side._engine._sessions:
            return False
        return handle in getattr(self.side.hosted(handle), self.name)

    def get(self, handle: str, default: Any = None) -> Any:
        return self.read(handle) if handle in self else default


def policy_scope(policy: NetworkPolicy) -> dict[str, Any]:
    """The network scope ``policy`` was built from, as a worker's controller host is sent it."""
    return {
        "destinations": [
            {"scheme": scheme, "host": host, "port": port, "allow_private_address": private}
            for scheme, host, port, private in sorted(policy.destinations)
        ],
        "public_web": policy.public_web,
        "allow_outbound_http": policy.allow_outbound_http,
    }
