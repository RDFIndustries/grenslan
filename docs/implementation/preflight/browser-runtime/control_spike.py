"""Disposable preflight spike B6: connect to the browser server over its Unix socket.

Not Grenslan service code or conformance evidence. The other spikes reach
the worker's control socket through a loopback TCP listener outside the
namespaces (gap G15). This spike starts a worker the same way, opens no TCP
listener, and calls Playwright's ``browser_type.connect()`` with a
``ws+unix://<control socket>:<ws path>`` URL, the form the ``ws`` WebSocket
library used by Playwright's driver accepts for Unix sockets. It records
whether that connects, opens a page and closes, the error text if not, and
whether the WebSocket path appears in any process's command line.

Usage (through run.sh): python control_spike.py
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from playwright.async_api import async_playwright

from worker import (
    Worker,
    assert_clean,
    assert_sandboxed,
    browser_processes,
    secret_in_command_lines,
    start_worker,
    stop_worker,
)

PAGE = "data:text/html,<title>control</title><p id='p'>over the unix socket</p>"


async def exercise(worker: Worker, url: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    async with async_playwright() as playwright:
        started = time.monotonic()
        browser = await playwright.chromium.connect(url, timeout=30000)
        out["connect_seconds"] = round(time.monotonic() - started, 2)
        out["browser_version"] = browser.version
        page = await browser.new_page()
        await page.goto(PAGE)
        out["page_text"] = await page.inner_text("#p")
        out["sandbox_problems"] = assert_sandboxed(browser_processes())["problems"]
        out["ws_path_in_command_lines"] = secret_in_command_lines(worker.ws_path)
        await page.close()
        await browser.close()
        out["closed"] = True
    return out


async def wrong_path(worker: Worker) -> str:
    """Control: the same socket with a different WebSocket path must be refused."""
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.connect(f"ws+unix://{worker.control_socket}:/wrong-path", timeout=10000)
        except Exception as error:  # the refusal is the result
            return f"refused: {type(error).__name__}: {str(error).splitlines()[0][:200]}"
        await browser.close()
        return "connected"


def main() -> dict[str, Any]:
    result: dict[str, Any] = {"profile": os.environ.get("SPIKE_PROFILE")}
    worker = start_worker(None)
    try:
        # start_worker also opens the loopback TCP relay the other spikes use; close it
        # so the Unix socket is the only way in.
        if worker.relay is not None:
            worker.relay.close()
            worker.relay = None
        result["launch"] = worker.launch_error or "ok"
        if not worker.launch_error:
            url = f"ws+unix://{worker.control_socket}:{worker.ws_path}"
            result["url_form"] = f"ws+unix://{worker.control_socket}:/<ws path>"
            try:
                result["unix"] = asyncio.run(asyncio.wait_for(exercise(worker, url), 60))
                result["ws_unix"] = True
            except Exception as error:  # the spike records whatever went wrong
                result["ws_unix"] = False
                result["error"] = f"{type(error).__name__}: {str(error)[:600]}"
            result["wrong_path"] = asyncio.run(wrong_path(worker))
    finally:
        stop_worker(worker)
    try:
        result["clean"] = assert_clean(worker)
    except AssertionError as failure:
        result["clean"] = json.loads(str(failure))
    return result


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
