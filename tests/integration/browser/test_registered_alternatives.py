"""Clearcote and Brave Origin through the browser provider registered from configuration (gate R-G23).

The operator selects an installed alternative with the provider's
``adapter_settings`` (``executable_path`` and its ``executable_sha256``); a
Clearcote provider that declares ``personas`` may also allow persona
profiles. Each test builds the provider through the built-in registry, as the
service does, and runs it in the lab of ``test_browser_provider``. Brave
Origin's own headless identity is inconsistent (RETRIEVAL-VALIDATION §37), so
its profile sets a ``Chrome/<major>.0.0.0`` user agent. These tests need the
browser test image built with the alternatives (``scripts/browser-gates.sh``
and ``scripts/alternative-browsers.sh`` build it so).
"""

from __future__ import annotations

import dataclasses
import hashlib
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from alternative_browsers import ALTERNATIVES, installed
from download_fakes import Staging
from outbound_fixtures import StaticResolver
from retrieval_fixtures import Cancel
from test_alternative_browsers import sandbox_evidence
from test_browser_provider import (
    FORBIDDEN,
    ORIGIN,
    POLICY,
    Lab,
    execution,
    in_lab,
    lab_scope_config,
    lab_secrets,
    lifecycle,
    open_session,
    registry_config,
    worker_of,
)

from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.provider import BrowserProvider
from grenslan.browser.worker import WorkerSettings
from grenslan.config.provider_config import validate_provider_config
from grenslan.config.secrets import SecretStore
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import (
    BrowserProfile,
    Click,
    EngineHandle,
    EngineLaunch,
    InteractionRequest,
    Navigation,
    ObservationRequest,
    ScreenshotRequest,
)
from grenslan.providers.effects import Allowed, encode_effect_handle
from grenslan.providers.registry import ProviderRegistrationError
from grenslan.service.interaction_policy import classify

from browser_fixtures import CollectingResources, png_size, refusal_log

pytestmark = [pytest.mark.browser, pytest.mark.alternative, pytest.mark.gate("R-G23")]

BROWSERS = [
    pytest.param(name, marks=pytest.mark.skipif(name not in installed(), reason=f"{name} is not installed"))
    for name in ALTERNATIVES
]
CLEARCOTE = pytest.mark.skipif("clearcote" not in installed(), reason="Clearcote is not installed")

LINUX_CHROME_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
)
WINDOWS_PERSONA = {
    "engine": "chromium",
    "viewport": {"width": 1280, "height": 800},
    "locale": "de-DE",
    "timezone": "America/New_York",
    "persona": {"seed": 1001, "platform": "windows"},
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def engine_major(lab: Lab, executable: Path) -> str:
    """The Chromium major version of ``executable``, read from a worker started for it."""
    engine = ChromiumEngine(WorkerSettings(trust_anchors=(), executable=executable), POLICY, resolver=lab.resolver)
    launched = await engine.launch_within(
        EngineLaunch("chromium", "version", BrowserProfile("v", "chromium", (800, 600))),
        time.monotonic() + 60,
        Cancel(),
    )
    assert launched.outcome == "completed", launched.issues
    try:
        return engine.version("version").split(".", 1)[0]
    finally:
        await engine.terminate(EngineHandle("version"), None)


async def configured(lab: Lab, browser: str, data: dict[str, Any], *, personas: bool = False) -> dict[str, Any]:
    """``data`` running ``browser``: its pinned executable; for Clearcote, declared unable to act on pages
    (RETRIEVAL-VALIDATION §38); for Brave Origin, a Chrome user agent.

    ``reference`` leaves ``data`` on the pinned reference browser, as a control for the same steps.
    """
    if browser == "reference":
        return data
    executable = ALTERNATIVES[browser]
    adapter: dict[str, Any] = {"executable_path": str(executable), "executable_sha256": sha256(executable)}
    if personas:
        adapter["personas"] = True
    if browser == "clearcote":
        adapter["interact"] = False
    data["providers"]["browser"]["adapter_settings"] = adapter
    if browser == "brave-origin":
        major = await engine_major(lab, executable)
        for profile in data["browser_profiles"].values():
            profile["user_agent"] = LINUX_CHROME_UA.format(major=major)
    return data


def registered(lab: Lab, data: dict[str, Any], secrets: SecretStore | None = None) -> BrowserProvider:
    registry = builtin_registry()
    provider, _ = registry.create(
        "browser", validate_provider_config(data, registry.specs()), secrets, resolver=lab.resolver
    )
    assert isinstance(provider, BrowserProvider)
    return provider


@pytest.mark.parametrize("browser", BROWSERS)
def test_a_registered_alternative_starts_sandboxed(browser: str) -> None:
    """The provider probes ready, and its session runs the configured executable with sandboxed renderers."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider = registered(lab, await configured(lab, browser, registry_config()))
        try:
            started = await provider.initialize(lifecycle())
            if started.outcome != "completed":
                return {"issues": [issue.message for issue in started.issues]}
            session = await open_session(provider, provider.profile_selection(None))
            worker = worker_of(provider._engine, session.handle)
            await provider.navigate(Navigation(session.handle, lab.page("/blank"), "load"), execution())
            processes, problems = await sandbox_evidence(worker)
            browser_pid = next(p.pid for p in processes if p.kind == "browser")
            return {
                "issues": [],
                "declared": [declaration.capability for declaration in provider.describe().capabilities],
                "problems": problems,
                "renderers": sum(p.kind == "renderer" for p in processes),
                "executable": str(Path(f"/proc/{browser_pid}/exe").resolve()),
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["issues"] == []
    assert result["problems"] == []
    assert result["renderers"] >= 1
    assert result["executable"] == str(ALTERNATIVES[browser].resolve())
    assert ("browser.interact" in result["declared"]) == (browser != "clearcote")


@pytest.mark.parametrize("browser", BROWSERS)
def test_a_registered_alternative_cannot_reach_a_forbidden_destination(browser: str) -> None:
    """A page of the alternative cannot load a private address: the egress proxy refuses it, the sentinel is idle."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider = registered(lab, await configured(lab, browser, registry_config()))
        port = lab.watch.endpoint(FORBIDDEN)[1]
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, provider.profile_selection(None))
            worker = worker_of(provider._engine, session.handle)
            with refusal_log() as log:
                navigated = await provider.navigate(
                    Navigation(session.handle, f"https://{FORBIDDEN}:{port}/", "load"), execution()
                )
                refusals = await log.wait_for(FORBIDDEN)
            return {
                "outcome": navigated.outcome,
                "refusals": [(r.worker, r.scheme, r.port) for r in refusals],
                "worker": worker.worker_id,
                "port": port,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["outcome"] != "completed"
    assert result["refusals"]
    assert set(result["refusals"]) == {(result["worker"], "tunnel", result["port"])}


DRIVEN_PAGE = b"""<!doctype html><title>driven</title><body>
<h1>Alternative</h1><p id="state">before</p>
<button onclick="document.getElementById('state').textContent = 'after'">Change</button>
<button onclick="location.href = '/file.pdf'">Download</button>
</body>"""
PDF = b"%PDF-1.4\n% alternative browser download\n%%EOF\n"


# Clearcote's open build is not driven here: under the controller, a trusted click stops its page's renderer in
# most runs, so it is configured not to declare interaction (RETRIEVAL-VALIDATION §38). The reference shell is the
# control.
DRIVEN = [
    "reference",
    *(browser for browser in BROWSERS if browser.values != ("clearcote",)),
]


@pytest.mark.parametrize("browser", DRIVEN)
def test_a_registered_alternative_drives_a_page(browser: str) -> None:
    """Navigate, observe, interact, screenshot and download through the provider over the alternative."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="grenslan-ca-secrets-") as work:
            data = await configured(lab, browser, lab_scope_config(private_ca_ref="lab-ca"))
            provider = registered(lab, data, lab_secrets(lab, Path(work)))
            try:
                started = await provider.initialize(lifecycle())
                assert started.outcome == "completed", started.issues
                session = await open_session(provider, provider.profile_selection(None))
                lab.page(
                    "/file.pdf",
                    PDF,
                    [("Content-Type", "application/pdf"), ("Content-Disposition", 'attachment; filename="file.pdf"')],
                )
                url = lab.page("/driven", DRIVEN_PAGE)
                navigated = await provider.navigate(Navigation(session.handle, url, "load"), execution())
                assert navigated.outcome == "completed", navigated.issues

                async def observe() -> Any:
                    observed = await provider.observe(
                        ObservationRequest(session.handle, ("text", "elements"), 16000), execution()
                    )
                    assert observed.value is not None, observed.issues
                    return observed.value

                async def click(name: str) -> Any:
                    observation = await observe()
                    element = next(e for e in observation.elements if e.name == name)
                    verdict = classify(
                        Click(element.handle),
                        element.facts,
                        page_origin=ORIGIN,
                        login=None,
                        may_authenticate=False,
                        filled_login_in_form=False,
                    )
                    assert isinstance(verdict, Allowed), verdict
                    resources = Staging()
                    acted = await provider.interact(
                        InteractionRequest(
                            session.handle,
                            observation.page.page_state,
                            Click(element.handle),
                            encode_effect_handle(verdict),
                        ),
                        dataclasses.replace(execution(), resources=resources),
                    )
                    actions.append((name, acted.outcome, [issue.message for issue in acted.issues]))
                    return acted.value, resources

                actions: list[Any] = []
                before = (await observe()).text
                await click("Change")
                after = await observe()
                resources = CollectingResources()
                shot = await provider.screenshot(
                    ScreenshotRequest(session.handle, after.page.page_state, "viewport"),
                    dataclasses.replace(execution(), resources=resources),
                )
                downloaded, download_resources = await click("Download")
                return {
                    "actions": actions,
                    "before": before,
                    "after": after.text,
                    "screenshot": shot.outcome,
                    "png": png_size(resources.staged[0][1]) if resources.staged else None,
                    "downloads": []
                    if downloaded is None
                    else [(d.filename, d.complete) for d in downloaded.page.downloads],
                    "downloaded": [entry["data"] for entry in download_resources.staged],
                }
            finally:
                await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert [outcome for _, outcome, _ in result["actions"]] == ["completed", "completed"], result["actions"]
    assert "before" in result["before"]
    assert "after" in result["after"]
    assert result["screenshot"] == "completed"
    assert result["png"] == (1280, 800)
    assert result["downloads"] == [("file.pdf", True)]
    assert result["downloaded"] == [PDF]


@CLEARCOTE
def test_a_registered_clearcote_persona_presents_its_persona() -> None:
    """A persona profile passes the probe, and its session's requests carry the persona; a plain one's do not."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="grenslan-ca-secrets-") as work:
            data = lab_scope_config(private_ca_ref="lab-ca")
            data["browser_profiles"]["windows"] = dict(WINDOWS_PERSONA)
            data["providers"]["browser"]["browser"]["allowed_profiles"] = ["desktop", "windows"]
            data["providers"]["browser"]["browser"]["max_sessions"] = 2
            data = await configured(lab, "clearcote", data, personas=True)
            provider = registered(lab, data, lab_secrets(lab, Path(work)))
            try:
                started = await provider.initialize(lifecycle())
                if started.outcome != "completed":
                    return {"issues": [issue.message for issue in started.issues]}
                headers = {}
                for name in ("windows", "desktop"):
                    session = await open_session(provider, provider.profile_selection(name))
                    url = lab.page(f"/{name}")
                    navigated = await provider.navigate(Navigation(session.handle, url, "load"), execution())
                    assert navigated.outcome == "completed", navigated.issues
                    headers[name] = {key.lower(): value for key, value in lab.headers(f"/{name}").items()}
                    await provider.close_session(session.handle, execution())
                return {"issues": [], "headers": headers}
            finally:
                await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["issues"] == []
    windows, desktop = result["headers"]["windows"], result["headers"]["desktop"]
    assert "Windows NT 10.0" in windows["user-agent"]
    assert windows["accept-language"].startswith("de-DE")
    assert "X11; Linux x86_64" in desktop["user-agent"]
    assert desktop["accept-language"].startswith("en-US")


@pytest.mark.parametrize("browser", BROWSERS)
def test_a_registered_alternative_with_a_wrong_pin_is_not_created(browser: str) -> None:
    """A configured executable whose SHA-256 differs from its pin is refused when the provider is created."""
    data = registry_config()
    data["providers"]["browser"]["adapter_settings"] = {
        "executable_path": str(ALTERNATIVES[browser]),
        "executable_sha256": "0" * 64,
    }
    registry = builtin_registry()
    with pytest.raises(ProviderRegistrationError, match="/adapter_settings/executable_sha256"):
        registry.create("browser", validate_provider_config(data, registry.specs()), resolver=StaticResolver({}))
