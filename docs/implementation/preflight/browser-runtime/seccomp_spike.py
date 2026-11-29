"""Disposable preflight spike B3: the seccomp rules Chromium's sandbox needs when confined.

Not Grenslan service code or conformance evidence. Runs one confined
browser worker under the seccomp profile run.sh selects (SPIKE_PROFILE),
opens a page with frames, checks the sandbox from /proc and stops the
worker. ``--trace`` instead runs the launcher under strace (with the
diagnostic profile) and lists each distinct clone, clone3, unshare, chroot
and setns call with its flags and result.

Usage (through run.sh): python seccomp_spike.py [--trace]
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections import Counter
from typing import Any

from playwright.async_api import async_playwright

from worker import Worker, assert_clean, assert_sandboxed, browser_processes, start_worker, stop_worker

FRAMES = "data:text/html," + "".join(f"<iframe srcdoc='<p>frame {n}</p>'></iframe>" for n in range(3))
EXERCISE_SECONDS = 60
TRACED = re.compile(r"^(?:\[pid\s+\d+\]\s+|\d+\s+)?(clone3?|unshare|chroot|setns)\((.*)\)\s+=\s+(.+)$")


async def exercise(worker: Worker) -> dict[str, Any]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect(worker.ws_endpoint, timeout=30000)
        page = await browser.new_page()
        await page.goto(FRAMES)
        await page.wait_for_timeout(500)
        evidence = assert_sandboxed(browser_processes())
        await browser.close()
    return evidence


def run_once(wrapper: list[str] | None = None) -> dict[str, Any]:
    worker = start_worker(None, wrapper=wrapper)
    result: dict[str, Any] = {"profile": os.environ.get("SPIKE_PROFILE")}
    try:
        if worker.launch_error:
            result["launch"] = worker.launch_error
        else:
            result["launch"] = "ok"
            try:
                result["sandbox"] = asyncio.run(asyncio.wait_for(exercise(worker), EXERCISE_SECONDS))
                result["sandboxed"] = True
            except AssertionError as failure:
                result["sandboxed"], result["sandbox"] = False, json.loads(str(failure))
            except TimeoutError:
                result["sandboxed"] = False
                result["error"] = f"no page within {EXERCISE_SECONDS} s; renderers: {[p.pid for p in browser_processes() if p.kind == 'renderer']}"
            except Exception as error:  # the spike records whatever went wrong
                result["sandboxed"], result["error"] = False, f"{type(error).__name__}: {str(error)[:300]}"
    finally:
        stop_worker(worker)
    try:
        result["clean"] = assert_clean(worker)
    except AssertionError as failure:
        result["clean"] = json.loads(str(failure))
    return result


def trace() -> dict[str, Any]:
    log = "/tmp/b3-trace.txt"
    result = run_once(["strace", "-f", "-qq", "-e", "trace=clone,clone3,unshare,chroot,setns", "-o", log])
    calls: Counter[str] = Counter()
    with open(log) as lines:
        for line in lines:
            match = TRACED.match(line.strip())
            if not match:
                continue
            syscall, arguments, outcome = match.groups()
            flags = re.search(r"flags=([A-Z_|0-9]+)", arguments) or re.search(r"^([A-Z_|0-9]+)", arguments)
            shown = flags.group(1) if flags else arguments[:80]
            if syscall == "clone" and "CLONE_NEW" not in shown:
                continue  # ordinary thread and process creation
            result_text = "ok" if not outcome.startswith("-1") else outcome.split("(")[0].strip()
            calls[f"{syscall}({shown}) -> {result_text}"] += 1
    return {"run": result, "calls": dict(sorted(calls.items()))}


if __name__ == "__main__":
    print(json.dumps(trace() if sys.argv[1:] == ["--trace"] else run_once(), indent=2))
