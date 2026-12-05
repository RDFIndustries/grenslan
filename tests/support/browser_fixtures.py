"""Detection of the pinned headless browser used by ``browser``-marked tests.

The browser exists only in the browser test image (``docker/Dockerfile.browser-test``,
built by ``scripts/browser-gates.sh``). A test run is allowed to launch it only
when Playwright is importable and the executable under ``PLAYWRIGHT_BROWSERS_PATH``
is byte-for-byte the build the maintainer approved.

``as_test_user`` serves the tests that start a worker inside a namespace from
``netns_fixtures``: Chromium refuses a sandboxed launch as user 0, so the body
first moves into a nested user namespace that maps the test's own user back.

The rest serves those tests too: ``refusal_log`` collects the browser egress
proxy's refusals, ``page_outcome`` and ``navigation_error`` drive a page with
the ``ATTEMPT`` script helpers, ``run_probe`` runs a command that prints a JSON
result and ``live_browsers`` lists running browser processes.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import re
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, Error

from grenslan.browser.sandbox import BROWSER_EXECUTABLE
from grenslan.providers.contract import InputResource, StagedResource

# Playwright 1.65.2 pins Chromium revision 1255; the headless shell is the only
# browser the image installs.
CHROMIUM_REVISION = "1255"
CHROMIUM_SHA256 = "24eb0a14de64ab0c9c2e283a5512ca817db64af8fd853cdb4d818f19a8e23b9b"
DEFAULT_BROWSERS_PATH = "/opt/ms-playwright"


def browser_executable() -> Path:
    """The headless shell's expected path under ``PLAYWRIGHT_BROWSERS_PATH``."""
    root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", DEFAULT_BROWSERS_PATH))
    shell = root / f"chromium_headless_shell-{CHROMIUM_REVISION}" / "chrome-headless-shell-linux64"
    return shell / "chrome-headless-shell"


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
