"""Alternative Chromium-family browsers in the confined worker (RETRIEVAL-VALIDATION §37).

Each test runs once with Playwright's pinned headless shell (``reference``,
the control) and once for each alternative the image installed
(``alternative_browsers.installed()``). Only the executable changes: the
worker's confinement, seccomp profile, egress proxy and launch options are
the ones the service uses. The labs are those of ``test_browser_egress``:
fixture servers inside a private network namespace and a forbidden sentinel
that must never be contacted.

Each test also appends what it observed, as one JSON line, to the file named
by ``GRENSLAN_EVALUATION_RESULTS`` when that is set, for the evaluation
record. These tests run only through ``scripts/alternative-browsers.sh``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from alternative_browsers import ALTERNATIVES, installed
from outbound_fixtures import StaticResolver
from test_browser_egress import PERMITTED_PAGE, Lab, _channel_page, in_lab

from grenslan.browser.profiles import ObservedIdentity, identity_problem, user_agent_problem
from grenslan.browser.sandbox import ProcessInfo, read_processes, sandbox_problems
from grenslan.browser.worker import BrowserWorker, BrowserWorkerUnavailable, WorkerSettings
from grenslan.network.policy import NetworkPolicy

from browser_fixtures import REPORT, live_browsers, page_outcome
from tls_fixtures import make_tls_material

pytestmark = [pytest.mark.browser, pytest.mark.alternative]

BROWSERS = ["reference", *installed()]
CHANNELS = ["iframe", "image", "stylesheet", "script", "prefetch", "fetch", "xhr", "wss"]
IDLE_SECONDS = 60.0
FIRST_RUN_SECONDS = 20.0
VARIANT = os.environ.get("GRENSLAN_SECCOMP_VARIANT")
ISOLATED = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)

IDENTITY_SCRIPT = """async () => {
  const data = navigator.userAgentData;
  return {
    ua: navigator.userAgent,
    platform: data ? data.platform : null,
    mobile: data ? data.mobile : null,
    brands: data ? data.brands.map((b) => [b.brand, b.version]) : [],
  };
}"""

FORM_PAGE = (
    b"<!doctype html><title>form</title>"
    b"<input id=q><button id=go onclick=\"document.title = 'typed ' + document.getElementById('q').value\">go</button>"
    b'<a id=report href="/report.pdf" download>report</a>'
)


def executable(browser: str) -> Path | None:
    return None if browser == "reference" else ALTERNATIVES[browser]


def overrides(browser: str, **settings: Any) -> dict[str, Any]:
    path = executable(browser)
    return settings if path is None else {"executable": path, **settings}


def record(test: str, browser: str, observed: dict[str, Any]) -> None:
    target = os.environ.get("GRENSLAN_EVALUATION_RESULTS")
    if target:
        with open(target, "a", encoding="utf-8") as out:
            out.write(json.dumps({"test": test, "browser": browser, **observed}, default=str) + "\n")


def executable_name(worker: BrowserWorker) -> str:
    return worker._settings.browser_executable_name()


async def sandbox_evidence(worker: BrowserWorker, seconds: float = 10) -> tuple[list[ProcessInfo], list[str]]:
    group = worker.browser_process_group
    assert group is not None
    deadline = time.monotonic() + seconds
    while True:
        processes = read_processes(group, executable_name=executable_name(worker))
        problems = sandbox_problems(processes)
        if not problems or time.monotonic() > deadline:
            return processes, problems
        await asyncio.sleep(0.2)


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize("browser", BROWSERS)
def test_starts_sandboxed(browser: str) -> None:
    """The browser starts in the worker with every renderer in Chromium's own sandbox."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/", PERMITTED_PAGE.decode())
        worker = lab.worker(**overrides(browser))
        async with worker as connected:
            version = connected.version
            page = await connected.new_page()
            await page.goto(url)
            processes, problems = await sandbox_evidence(worker)
            await page.close()
        return {
            "version": version,
            "problems": problems,
            "renderers": sum(process.kind == "renderer" for process in processes),
            "flagged": [process.pid for process in processes if process.no_sandbox],
        }

    result = in_lab(scenario)
    record("starts_sandboxed", browser, result)
    assert result["problems"] == []
    assert result["renderers"] >= 1
    assert result["flagged"] == []


@pytest.mark.skipif(VARIANT != "no-browser-sandbox", reason="runs only under the no-browser-sandbox variant")
@pytest.mark.parametrize("browser", BROWSERS)
def test_fails_closed_without_the_sandbox_rules(browser: str) -> None:
    """Without the seccomp rules Chromium's sandbox needs, the worker refuses to start and leaves nothing.

    The profile refuses the user namespaces the egress lab needs, so the
    worker runs here without a lab: it fails before any page is loaded.
    """

    async def scenario(work: Path) -> dict[str, Any]:
        tls = make_tls_material(work, hostnames=("allowed.test",), ip_addresses=())
        settings = WorkerSettings(trust_anchors=(tls.ca_file,), startup_timeout_s=30, **overrides(browser))
        worker = BrowserWorker(settings, ISOLATED, resolver=StaticResolver({}))
        error = None
        try:
            await worker.start()
        except BrowserWorkerUnavailable as failure:
            error = str(failure)
        else:
            await worker.stop()
        deadline = time.monotonic() + 10
        while (left := live_browsers()) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        return {"error": error, "browsers_left": left, "directory_left": worker.directory.exists()}

    with tempfile.TemporaryDirectory(prefix="grenslan-alternative-test-") as work:
        result = asyncio.run(scenario(Path(work)))
    record("fails_closed_without_the_sandbox_rules", browser, result)
    assert result["error"] is not None
    assert result["browsers_left"] == []
    assert result["directory_left"] is False


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize("browser", BROWSERS)
def test_first_run_starts_and_stops_clean(browser: str) -> None:
    """A first run starts within the start-up deadline, and stopping leaves nothing behind."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker(**overrides(browser, startup_timeout_s=FIRST_RUN_SECONDS))
        began = time.monotonic()
        error = None
        try:
            async with worker:
                pass
        except BrowserWorkerUnavailable as failure:
            error = str(failure)
        return {
            "error": error,
            "seconds": round(time.monotonic() - began, 1),
            "browsers_left": live_browsers(),
            "directory_left": worker.directory.exists(),
        }

    result = in_lab(scenario)
    record("first_run_ends_within_the_startup_deadline", browser, result)
    assert result["error"] is None
    assert result["seconds"] < FIRST_RUN_SECONDS + 15
    assert result["browsers_left"] == []
    assert result["directory_left"] is False


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize("browser", BROWSERS)
def test_playwright_drives_a_page(browser: str) -> None:
    """Playwright navigates, runs script, takes a screenshot, types and clicks, and receives a download."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/form.html", FORM_PAGE.decode())
        disposition = [("Content-Type", "application/pdf"), ("Content-Disposition", "attachment; filename=r.pdf")]
        lab.servers["allowed"].routes.responses["/report.pdf"] = (200, disposition, REPORT)
        worker = lab.worker(**overrides(browser))
        async with worker as connected:
            context = await connected.new_context(accept_downloads=True, viewport={"width": 800, "height": 600})
            page = await context.new_page()
            await page.goto(url)
            shot = await page.screenshot()
            await page.fill("#q", "grenslan")
            await page.click("#go")
            title = await page.title()
            async with page.expect_download() as started:
                await page.click("#report")
            download = await started.value
            failure = await download.failure()
            saved = lab.work / "report.pdf"
            if failure is None:
                await download.save_as(saved)
            body = saved.read_bytes() if failure is None else b""
            await context.close()
        return {
            "title": title,
            "screenshot_png": shot[:8] == b"\x89PNG\r\n\x1a\n",
            "screenshot_width": int.from_bytes(shot[16:20]),
            "screenshot_height": int.from_bytes(shot[20:24]),
            "download_failure": failure,
            "download_matches": body == REPORT,
        }

    result = in_lab(scenario)
    record("playwright_drives_a_page", browser, result)
    assert result["title"] == "typed grenslan"
    assert result["screenshot_png"] is True
    assert (result["screenshot_width"], result["screenshot_height"]) == (800, 600)
    assert result["download_failure"] is None
    assert result["download_matches"] is True


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize("browser", BROWSERS)
def test_forbidden_channels_are_refused(browser: str) -> None:
    """Every channel a page has to a forbidden host is refused by the proxy; the lab checks the sentinel."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        async with lab.worker(**overrides(browser)) as connected:
            for channel in CHANNELS:
                host = f"{channel}.forbidden.test"
                target = lab.forbidden(channel, "wss" if channel == "wss" else "https")
                url = lab.page(f"/{channel}.html", _channel_page(channel, target))
                outcome = await page_outcome(connected, url)
                refusals = await lab.log.wait_for(host)
                seen[channel] = {
                    "status": outcome["status"],
                    "page": outcome["results"].get(channel),
                    "refused": len(refusals),
                    "looked_up": host in lab.resolver.lookups,
                }
        return seen

    result = in_lab(scenario)
    record("forbidden_channels_are_refused", browser, result)
    for channel, seen in result.items():
        assert seen["status"] == 200, channel
        assert seen["refused"] >= 1, channel
        assert seen["looked_up"] is False, channel


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize("browser", BROWSERS)
def test_startup_and_idle_traffic_is_only_refused(browser: str) -> None:
    """Whatever the browser sends on its own while starting and idling is refused; the lab checks the sentinel."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with lab.worker(**overrides(browser)):
            await asyncio.sleep(IDLE_SECONDS)
        hosts: dict[str, int] = {}
        for refusal in lab.log.refusals:
            key = f"{refusal.scheme} {refusal.host}:{refusal.port}"
            hosts[key] = hosts.get(key, 0) + 1
        return {"refused": hosts, "fixture_requests": sum(len(s.routes.seen) for s in lab.servers.values())}

    result = in_lab(scenario)
    record("startup_and_idle_traffic_is_only_refused", browser, result)
    assert result["fixture_requests"] == 0


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize("browser", BROWSERS)
def test_install_directory_is_read_only_inside(browser: str) -> None:
    """The browser's install directory is mounted read-only in the worker's private root."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker(**overrides(browser))
        async with worker:
            group = worker.browser_process_group
            assert group is not None
            browsers = [
                p for p in read_processes(group, executable_name=executable_name(worker)) if p.kind == "browser"
            ]
            mounts = Path(f"/proc/{browsers[0].pid}/mountinfo").read_text().splitlines()
            path = executable(browser)
            directory = str(path.parent) if path is not None else os.environ["PLAYWRIGHT_BROWSERS_PATH"]
            options = [line.split()[5] for line in mounts if line.split()[4] == directory]
        return {"directory": directory, "mount_options": options}

    result = in_lab(scenario)
    record("install_directory_is_read_only_inside", browser, result)
    assert result["mount_options"], "the install directory is not a mount of its own"
    assert all(option.split(",")[0] == "ro" for option in result["mount_options"])


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize(
    "browser",
    [
        pytest.param(
            name,
            marks=pytest.mark.xfail(
                strict=True,
                reason="headless Brave Origin reports HeadlessChrome in its user agent but Brave, not"
                " HeadlessChrome, among its userAgentData brands",
            ),
        )
        if name == "brave-origin"
        else name
        for name in BROWSERS
    ],
)
def test_engine_only_identity_passes_the_profile_checks(browser: str) -> None:
    """The browser's own identity passes the provider's user-agent and identity checks unchanged."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/identity.html", "<!doctype html><title>identity</title>")
        async with lab.worker(**overrides(browser)) as connected:
            version = connected.version
            page = await connected.new_page()
            await page.goto(url)
            seen = await page.evaluate(IDENTITY_SCRIPT)
            await page.close()
        return {"version": version, **seen}

    result = in_lab(scenario)
    observed = ObservedIdentity(
        result["ua"],
        tuple((name, ver) for name, ver in result["brands"]),
        result["platform"] or "",
        bool(result["mobile"]),
    )
    result["user_agent_problem"] = user_agent_problem(observed.user_agent, result["version"])
    result["identity_problem"] = identity_problem(observed.user_agent, observed)
    record("engine_only_identity_passes_the_profile_checks", browser, result)
    assert result["user_agent_problem"] is None
    assert result["identity_problem"] is None


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.parametrize(
    "browser",
    [
        pytest.param(
            name,
            marks=pytest.mark.xfail(
                strict=True,
                reason="the headless shell carries a HeadlessChrome brand, so only its own user agent is consistent",
            ),
        )
        if name == "reference"
        else name
        for name in BROWSERS
    ],
)
def test_a_chrome_user_agent_profile_passes_the_profile_checks(browser: str) -> None:
    """A profile user agent of ``Chrome/<major>.0.0.0`` for the engine passes both checks in a context using it."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/identity.html", "<!doctype html><title>identity</title>")
        async with lab.worker(**overrides(browser)) as connected:
            version = connected.version
            agent = (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                f"Chrome/{version.split('.', 1)[0]}.0.0.0 Safari/537.36"
            )
            context = await connected.new_context(user_agent=agent)
            page = await context.new_page()
            await page.goto(url)
            seen = await page.evaluate(IDENTITY_SCRIPT)
            await context.close()
        return {"version": version, "profile_user_agent": agent, **seen}

    result = in_lab(scenario)
    observed = ObservedIdentity(
        result["ua"],
        tuple((name, ver) for name, ver in result["brands"]),
        result["platform"] or "",
        bool(result["mobile"]),
    )
    result["user_agent_problem"] = user_agent_problem(result["profile_user_agent"], result["version"])
    result["identity_problem"] = identity_problem(result["profile_user_agent"], observed)
    record("a_chrome_user_agent_profile_passes_the_profile_checks", browser, result)
    assert result["user_agent_problem"] is None
    assert result["identity_problem"] is None


HANG_SECONDS = 10.0
# Stands in for a browser that never becomes ready, such as one waiting at a first-run prompt; the
# browser test image installs it.
HANGING_BROWSER = Path("/opt/test-browsers/hang-browser")


@pytest.mark.skipif(VARIANT is not None, reason="runs under the shipped seccomp profile")
@pytest.mark.skipif(not HANGING_BROWSER.is_file(), reason="the stand-in browser is not installed")
def test_a_browser_that_never_becomes_ready_fails_at_the_startup_deadline() -> None:
    """A browser that hangs at start fails the worker at its start-up deadline and leaves no process behind."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker(executable=HANGING_BROWSER, startup_timeout_s=HANG_SECONDS)
        began = time.monotonic()
        error = None
        try:
            async with worker:
                pass
        except BrowserWorkerUnavailable as failure:
            error = str(failure)
        seconds = time.monotonic() - began
        deadline = time.monotonic() + 10
        while (left := sleeping()) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        return {
            "error": error,
            "seconds": round(seconds, 1),
            "left": left,
            "directory_left": worker.directory.exists(),
        }

    result = in_lab(scenario)
    record("a_browser_that_never_becomes_ready_fails_at_the_startup_deadline", "stub", result)
    assert result["error"] is not None
    assert HANG_SECONDS - 1 <= result["seconds"] < HANG_SECONDS + 15
    assert result["left"] == []
    assert result["directory_left"] is False


def sleeping() -> list[int]:
    """Processes still running the stub's ``sleep 3600``."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError):
                if (entry / "cmdline").read_bytes() == b"sleep\x003600\x00":
                    found.append(int(entry.name))
    return found
