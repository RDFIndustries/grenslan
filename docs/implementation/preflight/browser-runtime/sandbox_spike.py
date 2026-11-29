"""Disposable preflight spike B2: Chromium's sandbox inside the confined worker.

Not Grenslan service code or conformance evidence. Run once per seccomp
profile by run.sh (SPIKE_PROFILE):

- candidate: the browser launches; every renderer, checked from /proc
  outside the namespaces, has Chromium's own seccomp filter beyond Docker's
  and sits in nested PID and user namespaces; no process has --no-sandbox.
  Also records what chrome://sandbox reports, if the headless shell serves it.
- shipped: Grenslan's current profile lacks the sandbox's namespace calls;
  no page may load, and no unsandboxed renderer may appear at any point
  while the worker runs (sampled throughout, not only at the end).
- no-userns: Docker's default alone; the confining launcher cannot make its
  namespaces and exits with status 70, so no browser starts.

It also checks that the launcher refuses ``chromiumSandbox`` false before
anything starts.

Usage (through run.sh): python sandbox_spike.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from typing import Any

from playwright.async_api import async_playwright

from worker import (
    DRIVER,
    HERE,
    RendererWatch,
    Worker,
    assert_clean,
    assert_sandboxed,
    browser_processes,
    secret_in_command_lines,
    start_worker,
    stop_worker,
)

FRAMES = "data:text/html," + "".join(f"<iframe srcdoc='<p>frame {n}</p>'></iframe>" for n in range(3))
PAGE_SECONDS = 60


async def exercise(worker: Worker) -> dict[str, Any]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect(worker.ws_endpoint, timeout=30000)
        page = await browser.new_page()
        await page.goto(FRAMES)
        await page.wait_for_timeout(500)
        evidence: dict[str, Any] = {"renderer_check": assert_sandboxed(browser_processes()),
                                    "ws_path_in_command_lines": secret_in_command_lines(worker.ws_path)}
        try:
            await page.goto("chrome://sandbox", timeout=10000)
            evidence["chrome_sandbox_page"] = (await page.inner_text("body"))[:600]
        except Exception as error:  # the page may not exist in the headless shell
            evidence["chrome_sandbox_page"] = f"unavailable: {type(error).__name__}: {str(error).splitlines()[0][:200]}"
        await browser.close()
    return evidence


def refuses_sandbox_false() -> dict[str, Any]:
    options = json.dumps({"chromiumSandbox": False, "headless": True})
    completed = subprocess.run([str(DRIVER / "node"), str(HERE / "launch_server.js")], input=options,
                               capture_output=True, text=True, timeout=30,
                               env={**os.environ, "PLAYWRIGHT_DRIVER_PACKAGE": str(DRIVER / "package")})
    return {"exit": completed.returncode, "stderr": completed.stderr.strip()[:200],
            "browser_started": bool(browser_processes())}


def main() -> dict[str, Any]:
    result: dict[str, Any] = {"profile": os.environ.get("SPIKE_PROFILE")}
    worker = start_worker(None)
    watch = RendererWatch().__enter__()
    try:
        result["launch"] = worker.launch_error or "ok"
        result["launcher_exit_at_start"] = worker.process.poll()
        if not worker.launch_error and worker.ws_endpoint:
            try:
                result["sandbox"] = asyncio.run(asyncio.wait_for(exercise(worker), PAGE_SECONDS))
                result["page_loaded"] = True
            except TimeoutError:
                result["page_loaded"] = False
                result["error"] = f"no page within {PAGE_SECONDS} s"
            except AssertionError as failure:
                result["page_loaded"], result["sandbox"] = True, {"problems": json.loads(str(failure))["problems"]}
            except Exception as error:  # the spike records whatever went wrong
                result["page_loaded"], result["error"] = False, f"{type(error).__name__}: {str(error)[:300]}"
    finally:
        watch.__exit__()
        result["renderers_over_lifetime"] = watch.summary()
        stop_worker(worker)
    try:
        result["clean"] = assert_clean(worker)
    except AssertionError as failure:
        result["clean"] = json.loads(str(failure))
    if result["profile"] == "candidate":
        result["refuses_sandbox_false"] = refuses_sandbox_false()
    return result


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
