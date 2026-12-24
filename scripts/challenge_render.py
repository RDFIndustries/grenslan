"""Render live pages for ``challenge_markers_live.py``, inside the ``grenslan:browser-test`` image only.

The browser is Grenslan's own browser provider, configured as an operator would
(``/e/providers.yaml`` with the browser provider enabled over the public web):
its sessions run Chromium sandboxed in a confined worker that refuses to start
unless /proc shows the renderers sandboxed, and every connection goes through
the worker's egress proxy, so private, loopback and link-local destinations are
refused. There is no unsandboxed fallback.

``DIR/sandbox.json`` records whether the provider became ready; when it did not,
no target is loaded and the exit status is 3. For each ``NAME=URL`` target one
session loads the page once and observes it after the settle time:
``NAME.dom.html`` is the observed DOM and ``NAME.json`` the status of the page's
own document response, the final URL, the challenge signal headers the provider
reports for that response and any error. The provider does not keep the
document response's body, so the document route is judged by its headers
alone. Page bodies are written to files only, never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import subprocess
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from grenslan.config.provider_config import validate_provider_config
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.staging import RequestStaging

SANDBOX_UNCONFIRMED = 3
NAVIGATION_TIMEOUT_MS = 30000
PROVIDER = "browser"
EXAMPLE = Path("/e/providers.yaml")
_SETTINGS: dict[str, Any] = {
    "engine": "chromium",
    "controller": "playwright",
    "max_sessions": 1,
    "session_lifetime_ms": 300000,
    "max_interactions": 1,
    "max_pages": 1,
    "max_screenshot_pixels": 1_000_000,
    "profile_selection": "default",
    "allowed_profiles": ["live"],
    "default_profile": "live",
}


class _Never:
    """A cancellation that is never requested."""

    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--settle-ms", type=int, default=8000)
    parser.add_argument("--user-agent", help="a user agent; {chrome_version} becomes the engine's version")
    parser.add_argument("--signal-header", action="append", default=[], dest="signal_headers")
    parser.add_argument("targets", nargs="+", metavar="NAME=URL")
    return parser.parse_args(argv)


def engine_version() -> str:
    """The installed engine's version in the reduced form Chrome reports: ``<major>.0.0.0``."""
    found = subprocess.run(
        ["/usr/bin/dpkg-query", "-W", "-f=${Version}", "chromium-headless-shell"],
        capture_output=True,
        text=True,
        check=True,
    )
    return found.stdout.split(".", 1)[0] + ".0.0.0"


def fill_user_agent(template: str, version: str) -> str:
    """``template`` with ``{chrome_version}`` replaced by ``version``."""
    return template.replace("{chrome_version}", version)


def configuration(user_agent: str | None) -> dict[str, Any]:
    """The example configuration with only the browser provider, enabled over the public web."""
    data: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    data["providers"] = {
        PROVIDER: {
            "family": "browser",
            "implementation": "browser",
            "enabled": True,
            "network_scope": "browser_web",
            "disclosure_scope": "browser_pages",
            "limits": {"max_temp_bytes": 64 * 1024 * 1024},
            "browser": dict(_SETTINGS),
        }
    }
    data["routing"] = {family: [] for family in data["routing"]}
    data["routing"]["browser"] = [PROVIDER]
    data["network_scopes"]["browser_web"] = {"public_web": True, "allow_outbound_http": False, "destinations": []}
    data["disclosure_scopes"]["browser_pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    profile: dict[str, Any] = {"engine": "chromium", "viewport": {"width": 1280, "height": 800}}
    if user_agent is not None:
        profile["user_agent"] = user_agent
    data["browser_profiles"] = {"live": profile}
    return data


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")


def _context(providers: ProviderSet, staging: RequestStaging, seconds: float) -> pc.ProviderExecutionContext:
    limits = providers.limits(PROVIDER)
    fields = {field.name: int(limits[field.name]) for field in dataclasses.fields(pc.Limits) if field.name in limits}
    return pc.ProviderExecutionContext(
        request_id="req_challenge_render",
        operation_id=None,
        provider_id=PROVIDER,
        deadline_monotonic=time.monotonic() + seconds,
        limits=pc.Limits(**fields),
        budget_handle="budget_challenge_render",
        resource_scope=(),
        resources=staging,
        cancellation=_Never(),
        network_scope_id=PROVIDER,
        disclosure_scope_id=PROVIDER,
    )


async def _render(
    providers: ProviderSet, name: str, url: str, options: argparse.Namespace, staging: RequestStaging
) -> None:
    facts: dict[str, object] = {"url": url, "final_url": None, "status": None, "content_type": "text/html"}
    facts.update(signal_headers=[], user_agent=options.user_agent, error=None)
    provider = providers.provider(PROVIDER)
    seconds = (NAVIGATION_TIMEOUT_MS + options.settle_ms) / 1000 + 30
    profile = provider.profile_selection(None)
    created = await provider.create_session(
        pc.BrowserSessionRequest(profile, int(_SETTINGS["session_lifetime_ms"]), transient=True),
        _context(providers, staging, seconds),
    )
    if created.value is None:
        facts["error"] = f"no session: {'; '.join(issue.message for issue in created.issues)}"
        _write_json(options.out / f"{name}.json", facts)
        return
    session = created.value.handle
    try:
        loaded = await provider.navigate(pc.Navigation(session, url, "dom_ready"), _context(providers, staging, 45))
        page = loaded.value
        if page is None:
            facts["error"] = "; ".join(f"{issue.code}: {issue.message}" for issue in loaded.issues) or "no page"
            return
        facts["status"] = page.http_status
        facts["final_url"] = page.url
        wanted = {header.lower() for header in options.signal_headers}
        facts["signal_headers"] = [[key, value] for key, value in page.signal_headers if key in wanted]
        await asyncio.sleep(options.settle_ms / 1000)
        observed = await provider.observe(
            pc.ObservationRequest(session, ("dom",), 1000), _context(providers, staging, 30)
        )
        if observed.value is None:
            facts["error"] = "; ".join(f"{issue.code}: {issue.message}" for issue in observed.issues) or "no DOM"
            return
        facts["final_url"] = observed.value.page.url
        for staged in observed.value.staged:
            if staged.representation == "html":
                with staging.open(staged.staged.handle) as dom:
                    (options.out / f"{name}.dom.html").write_bytes(dom.read())
                break
    except Exception as error:  # noqa: BLE001 - one target's failure is recorded and the next target still runs
        facts["error"] = f"{type(error).__name__}: {str(error).splitlines()[0] if str(error) else ''}"
    finally:
        await provider.close_session(session, _context(providers, staging, 30))
        _write_json(options.out / f"{name}.json", facts)


async def _main(options: argparse.Namespace) -> int:
    targets = [target.split("=", 1) for target in options.targets]
    user_agent = fill_user_agent(options.user_agent, engine_version()) if options.user_agent else None
    registry = builtin_registry()
    config = validate_provider_config(configuration(user_agent), registry.specs())
    providers = await ProviderSet.start(config, registry, resolver=system_resolver)
    try:
        try:
            providers.provider(PROVIDER)
        except LookupError:
            problems = [issue.message for issue in providers.health(PROVIDER).issues] or ["the provider is not ready"]
            _write_json(options.out / "sandbox.json", {"confirmed": False, "problems": problems})
            return SANDBOX_UNCONFIRMED
        _write_json(options.out / "sandbox.json", {"confirmed": True, "problems": []})
        with tempfile.TemporaryDirectory() as work:
            async with RequestStaging(max_temp_bytes=64 * 1024 * 1024, root=Path(work)) as staging:
                for name, url in targets:
                    await _render(providers, name, url, options, staging)
    finally:
        await providers.shutdown()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(_arguments(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
