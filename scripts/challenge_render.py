"""Render live pages for ``challenge_markers_live.py``, inside the ``grenslan:browser-test`` image only.

The browser is Grenslan's own confined worker (``grenslan.browser.worker``):
Chromium runs with its sandbox, the worker refuses to start unless /proc shows
the renderers sandboxed, and every connection goes through the worker's egress
proxy under a public-web network scope, so private, loopback and link-local
destinations are refused. There is no unsandboxed fallback.

``DIR/sandbox.json`` records whether the worker started; when it did not, no
target is loaded and the exit status is 3. For each ``NAME=URL`` target the
page is loaded once (``domcontentloaded``); ``NAME.doc.html`` is the document
response body, ``NAME.dom.html`` the DOM after the settle time, and ``NAME.json``
the status, final URL, content type, each line of the response headers named
with ``--signal-header`` (nothing else, so no cookie is written) and any error. Page
bodies are written to files only, never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from grenslan.browser.worker import BrowserWorker, BrowserWorkerUnavailable, WorkerSettings
from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy

SANDBOX_UNCONFIRMED = 3
_ENGINE_VERSION = re.compile(r"Chrome/([0-9.]+)")
NAVIGATION_TIMEOUT_MS = 30000


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--settle-ms", type=int, default=8000)
    parser.add_argument("--user-agent", help="a user agent; {chrome_version} becomes the engine's version")
    parser.add_argument("--signal-header", action="append", default=[], dest="signal_headers")
    parser.add_argument("targets", nargs="+", metavar="NAME=URL")
    return parser.parse_args(argv)


def fill_user_agent(template: str, engine: str) -> str:
    """``template`` with ``{chrome_version}`` replaced by the Chrome version named in ``engine``."""
    match = _ENGINE_VERSION.search(engine)
    return template.replace("{chrome_version}", match.group(1)) if match else template


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")


async def _render(browser: Any, name: str, url: str, options: argparse.Namespace) -> None:
    facts: dict[str, object] = {"url": url, "final_url": None, "status": None, "content_type": None}
    facts.update(signal_headers=[], user_agent=None, error=None)
    chosen = fill_user_agent(options.user_agent, f"Chrome/{browser.version}") if options.user_agent else None
    context = await browser.new_context(**({"user_agent": chosen} if chosen else {}))
    try:
        page = await context.new_page()
        facts["user_agent"] = await page.evaluate("navigator.userAgent")
        response = await page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
        if response is not None:
            # ``headers_array`` keeps each line of a repeated header, as Grenslan's browser route reads them.
            lines = [(entry["name"].lower(), entry["value"]) for entry in await response.headers_array()]
            wanted = {header.lower() for header in options.signal_headers}
            facts["status"] = response.status
            facts["content_type"] = next((value for key, value in lines if key == "content-type"), None)
            facts["signal_headers"] = [[key, value] for key, value in lines if key in wanted]
            (options.out / f"{name}.doc.html").write_bytes(await response.body())
        await page.wait_for_timeout(options.settle_ms)
        facts["final_url"] = page.url
        (options.out / f"{name}.dom.html").write_text(await page.content(), encoding="utf-8")
    except Exception as error:  # noqa: BLE001 - one target's failure is recorded and the next target still runs
        facts["error"] = f"{type(error).__name__}: {str(error).splitlines()[0] if str(error) else ''}"
    finally:
        await context.close()
    _write_json(options.out / f"{name}.json", facts)


async def _main(options: argparse.Namespace) -> int:
    targets = [target.split("=", 1) for target in options.targets]
    policy = NetworkPolicy.from_scope(
        {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
    )
    try:
        async with BrowserWorker(WorkerSettings(trust_anchors=()), policy, resolver=system_resolver) as browser:
            _write_json(options.out / "sandbox.json", {"confirmed": True, "problems": []})
            for name, url in targets:
                await _render(browser, name, url, options)
    except BrowserWorkerUnavailable as error:
        _write_json(options.out / "sandbox.json", {"confirmed": False, "problems": [str(error)]})
        return SANDBOX_UNCONFIRMED
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(_arguments(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
