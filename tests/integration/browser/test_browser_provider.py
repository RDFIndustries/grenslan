"""The browser provider with the real confined Chromium (gates R-G05 and R-G23, RETRIEVAL-VALIDATION §5).

These tests need the pinned headless browser and run only in the browser
test image (``scripts/browser-gates.sh``). Each lab runs in a private user and
network namespace, as the test's own user (``browser_fixtures.as_test_user``),
with:

- ``allowed.test`` at 9.9.9.10, an HTTPS fixture on port 8443 with a
  certificate from a test CA that the directly built providers trust; the
  server records each request's headers, so a page at ``/headers/<n>`` shows
  what the browser sent for that navigation;
- 10.0.0.5, a private address nothing admits, where a sentinel records any
  contact.

Most tests build ``BrowserProvider`` directly from ``ChromiumEngine`` and
``PlaywrightController`` so the engine can trust the test CA. The tests named
``via_registry`` create the provider from configuration through
``builtin_registry()``, as the service does. Pages are opened through the
controller's context of a session, so each test drives them directly.

The measurement test records each session's startup time and memory, and the
user-agent test records whether Chromium's brands follow an overridden user
agent, as JSON next to the gate results (``--gate-results``), or under
``evidence/browser/`` when there are none.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
import signal
import statistics
import tempfile
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from netns_fixtures import run_in_namespace
from network_fixtures import Sentinel, sentinel
from outbound_fixtures import FixtureServer, StaticResolver, fixture_server
from playwright.async_api import Page
from retrieval_fixtures import Cancel, limits

from grenslan.browser.controller import DEFAULT_MAX_DOWNLOADS_PER_ACTION
from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.provider import BrowserProvider
from grenslan.browser.remote import RemoteController
from grenslan.browser.sandbox import read_processes, sandbox_problems
from grenslan.browser.worker import BrowserWorker, WorkerSettings
from grenslan.config.provider_config import validate_provider_config
from grenslan.config.secrets import SecretStore
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import (
    BrowserProfile,
    BrowserSession,
    BrowserSessionRequest,
    LifecycleContext,
    Navigation,
    ProviderExecutionContext,
)

from browser_fixtures import (
    HostedSide,
    HostedWorker,
    as_test_user,
    hosted_worker,
    live_browsers,
    policy_scope,
    refusal_log,
)
from config_fixtures import connected_config
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.browser

ALLOWED, FORBIDDEN = "9.9.9.10", "10.0.0.5"
ADDRESSES = [FORBIDDEN, ALLOWED]
PORT = 8443
ORIGIN = f"https://allowed.test:{PORT}"
# A second site the policy allows, served by the same fixture, so a page can hold a cross-site frame.
FRAMES_ORIGIN = f"https://frames.test:{PORT}"
HTML = [("Content-Type", "text/html; charset=utf-8")]
BLANK = b"<!doctype html><title>page</title>"
LAB_SECONDS = 300.0
LIFECYCLE_SECONDS = 60.0
LIFETIME_MS = 600_000
NAVIGATIONS = 3
MEASURED_SESSIONS = 5
# The headless shell's own user agent names its full version, not the reduced <major>.0.0.0.
HEADLESS_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/{version} Safari/537.36"
)
CHROME_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
BRAND = re.compile(r'"((?:[^"\\]|\\.)*)";v="([^"]*)"')

POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [
            {"scheme": "https", "host": "allowed.test", "port": PORT},
            {"scheme": "https", "host": "frames.test", "port": PORT},
        ],
        "public_web": False,
        "allow_outbound_http": False,
    },
    retrieval=True,
)

FIXED = BrowserProfile(
    "fixed",
    "chromium",
    (1280, 720),
    screen=(1920, 1080),
    locale="en-GB",
    timezone="Europe/Stockholm",
    device_scale_factor=2.0,
)
OTHER = BrowserProfile(
    "other",
    "chromium",
    (1024, 640),
    screen=(1366, 768),
    locale="sv-SE",
    timezone="America/New_York",
    device_scale_factor=1.0,
)


def chrome_profile(major: str) -> BrowserProfile:
    """``FIXED`` left as the engine is, yet naming ``Chrome/<major>``, which the engine's client hints contradict."""
    return dataclasses.replace(FIXED, profile_id="chrome", user_agent=CHROME_UA.format(major=major), identity="engine")


# ``FIXED`` with the engine left as it is: the headless shell's own user agent and brands.
ENGINE_FIXED = dataclasses.replace(FIXED, profile_id="engine", identity="engine")


@dataclass
class Lab:
    tls: TlsMaterial
    server: FixtureServer
    resolver: StaticResolver
    watch: Sentinel

    def engine(self, policy: NetworkPolicy = POLICY, *, hosted: bool = False) -> ChromiumEngine:
        return ChromiumEngine(
            WorkerSettings(trust_anchors=(self.tls.ca_file,)),
            policy,
            resolver=self.resolver,
            worker_factory=hosted_worker if hosted else None,
        )

    def provider(
        self,
        profiles: list[BrowserProfile],
        *,
        selection: str = "default",
        max_sessions: int = 2,
        policy: NetworkPolicy = POLICY,
        max_screenshot_pixels: int = 10_000_000,
        background_write_hosts: frozenset[str] = frozenset(),
    ) -> tuple[BrowserProvider, ChromiumEngine, RemoteController]:
        """A provider over ``profiles`` whose engine and workers' controllers both use ``policy``."""
        return self._provider(
            profiles, selection, max_sessions, policy, max_screenshot_pixels, background_write_hosts, hosted=False
        )

    def hosted_provider(
        self,
        profiles: list[BrowserProfile],
        *,
        selection: str = "default",
        max_sessions: int = 2,
        policy: NetworkPolicy = POLICY,
        max_screenshot_pixels: int = 10_000_000,
        background_write_hosts: frozenset[str] = frozenset(),
    ) -> tuple[BrowserProvider, ChromiumEngine, HostedSide]:
        """``provider``, its controller hosts in the test process, for tests that read a controller's page state."""
        provider, engine, remote = self._provider(
            profiles, selection, max_sessions, policy, max_screenshot_pixels, background_write_hosts, hosted=True
        )
        return provider, engine, HostedSide(remote, engine)

    def _provider(
        self,
        profiles: list[BrowserProfile],
        selection: str,
        max_sessions: int,
        policy: NetworkPolicy,
        max_screenshot_pixels: int,
        background_write_hosts: frozenset[str],
        *,
        hosted: bool,
    ) -> tuple[BrowserProvider, ChromiumEngine, RemoteController]:
        engine = self.engine(policy, hosted=hosted)
        worker_settings = WorkerSettings(trust_anchors=())
        controller = RemoteController(
            engine,
            {
                "network_scope": policy_scope(policy),
                "retrieval": policy.retrieval,
                "navigation_timeout_s": worker_settings.navigation_timeout_s,
                "screenshot_max": list(worker_settings.screenshot_max),
                "max_screenshot_pixels": max_screenshot_pixels,
                "max_downloads_per_action": DEFAULT_MAX_DOWNLOADS_PER_ACTION,
                "max_action_bytes": worker_settings.max_bytes,
                "background_write_hosts": sorted(background_write_hosts),
            },
        )
        provider = BrowserProvider(
            settings=browser_settings(
                allowed=[profile.profile_id for profile in profiles],
                selection=selection,
                max_sessions=max_sessions,
            ),
            profiles={profile.profile_id: profile for profile in profiles},
            engine=engine,
            controller=controller,
        )
        return provider, engine, controller

    def page(self, path: str, body: bytes = BLANK, headers: list[tuple[str, str]] | None = None) -> str:
        self.server.routes.responses[path] = (200, HTML if headers is None else headers, body)
        return f"{ORIGIN}{path}"

    def headers(self, path: str) -> dict[str, str]:
        """The headers of the last request the fixture server saw for ``path``."""
        seen = [request for request in self.server.routes.seen if request.path == path]
        assert seen, f"the fixture server saw no request for {path}"
        return seen[-1].headers

    def count(self, path: str) -> int:
        return sum(1 for request in self.server.routes.seen if request.path == path)


def browser_settings(*, allowed: list[str], selection: str = "default", max_sessions: int = 2) -> dict[str, Any]:
    return {
        "engine": "chromium",
        "controller": "playwright",
        "max_sessions": max_sessions,
        "session_lifetime_ms": LIFETIME_MS,
        "max_interactions": 50,
        "max_pages": 10,
        "max_screenshot_pixels": 10_000_000,
        "profile_selection": selection,
        "allowed_profiles": allowed,
        "default_profile": allowed[0],
    }


def in_lab[T](scenario: Callable[[Lab], Coroutine[Any, Any, T]], *, seconds: float = LAB_SECONDS) -> T:
    """Run ``scenario`` with the HTTPS fixture, as the test's own user, then require an untouched sentinel.

    The whole lab is stopped after ``seconds``.
    """
    uid, gid = os.getuid(), os.getgid()

    def body() -> T:
        as_test_user(uid, gid)
        with tempfile.TemporaryDirectory(prefix="grenslan-provider-test-") as work:
            tls = make_tls_material(Path(work), hostnames=("allowed.test", "frames.test"), ip_addresses=())
            resolver = StaticResolver({"allowed.test": [ALLOWED], "frames.test": [ALLOWED]})
            with fixture_server(tls, host=ALLOWED, port=PORT) as server, sentinel([FORBIDDEN]) as watch:
                return run_lab(Lab(tls, server, resolver, watch), scenario)

    return run_in_namespace(ADDRESSES, body, timeout=seconds)


def run_lab[T](lab: Lab, scenario: Callable[[Lab], Coroutine[Any, Any, T]]) -> T:
    result = asyncio.run(scenario(lab))
    lab.watch.assert_untouched()
    return result


def lifecycle() -> LifecycleContext:
    return LifecycleContext("browser", time.monotonic() + LIFECYCLE_SECONDS, Cancel())


def execution() -> ProviderExecutionContext:
    return ProviderExecutionContext(
        request_id="req_browser_test",
        operation_id=None,
        provider_id="browser",
        deadline_monotonic=time.monotonic() + LIFECYCLE_SECONDS,
        limits=limits(),
        budget_handle="budget_browser_test",
        resource_scope=(),
        resources=cast(Any, None),
        cancellation=Cancel(),
        network_scope_id="browser_lab",
        disclosure_scope_id="browser_pages",
    )


async def open_session(provider: BrowserProvider, profile: BrowserProfile) -> BrowserSession:
    result = await provider.create_session(BrowserSessionRequest(profile, LIFETIME_MS, False), execution())
    assert result.outcome == "completed", result.issues
    assert result.value is not None
    return result.value


def worker_of(engine: ChromiumEngine, handle: str) -> BrowserWorker:
    worker = engine._sessions[handle].worker
    assert isinstance(worker, BrowserWorker)
    return worker


async def engine_version(lab: Lab) -> str:
    """The version of the pinned browser, as a worker of its own reports it in its host's hello."""
    async with BrowserWorker(WorkerSettings(trust_anchors=()), POLICY, resolver=lab.resolver) as connection:
        return connection.browser_version


async def engine_major(lab: Lab) -> str:
    return (await engine_version(lab)).split(".", 1)[0]


IDENTITY = """() => {
  const intl = Intl.DateTimeFormat().resolvedOptions();
  const data = navigator.userAgentData;
  return {
    user_agent: navigator.userAgent,
    brands: data ? data.brands.map((entry) => [entry.brand, entry.version]) : null,
    platform: data ? data.platform : null,
    mobile: data ? data.mobile : null,
    timezone: intl.timeZone,
    locale: intl.locale,
    screen: [screen.width, screen.height],
    device_pixel_ratio: devicePixelRatio,
    viewport: [innerWidth, innerHeight],
  };
}"""


def header_brands(value: str | None) -> list[list[str]] | None:
    """The brand list of a ``Sec-CH-UA`` header value, or None when the header was not sent."""
    if value is None:
        return None
    return [[name, version] for name, version in BRAND.findall(value)]


async def identity(lab: Lab, page: Page, step: int) -> dict[str, Any]:
    """What the page and the request for it showed after navigating to ``/headers/<step>``."""
    path = f"/headers/{step}"
    await page.goto(lab.page(path))
    observed: dict[str, Any] = await page.evaluate(IDENTITY)
    sent = lab.headers(path)
    observed["sent"] = {
        "sec-ch-ua": header_brands(sent.get("sec-ch-ua")),
        "sec-ch-ua-mobile": sent.get("sec-ch-ua-mobile"),
        "sec-ch-ua-platform": sent.get("sec-ch-ua-platform"),
        "accept-language": sent.get("accept-language"),
        "user-agent": sent.get("user-agent"),
    }
    return observed


async def identities(lab: Lab, page: Page, first: int = 0) -> list[dict[str, Any]]:
    """The identity at the first navigation and after each of ``NAVIGATIONS`` more."""
    return [await identity(lab, page, step) for step in range(first, first + NAVIGATIONS + 1)]


def assert_profile_identity(snapshots: list[dict[str, Any]], profile: BrowserProfile, version: str) -> None:
    """Every snapshot shows the same identity, and it is the profile's, with headers matching the page."""
    major = version.split(".", 1)[0]
    desktop = profile.identity == "desktop"
    expected_ua = profile.user_agent or (
        CHROME_UA.format(major=major) if desktop else HEADLESS_UA.format(version=version)
    )
    headless = "HeadlessChrome/" in expected_ua
    first = snapshots[0]
    assert all(snapshot == first for snapshot in snapshots), snapshots
    assert first["user_agent"] == expected_ua
    assert first["sent"]["user-agent"] == expected_ua
    assert (first["platform"], first["mobile"]) == ("Linux", False)
    brands = first["brands"]
    assert any(version.split(".", 1)[0] == major for _, version in brands), brands
    assert any(name == "HeadlessChrome" for name, _ in brands) == headless, brands
    assert any(name == "Google Chrome" for name, _ in brands) == desktop, brands
    assert first["sent"]["sec-ch-ua"] == brands
    assert first["sent"]["sec-ch-ua-platform"] == '"Linux"'
    assert first["sent"]["sec-ch-ua-mobile"] == "?0"
    assert first["sent"]["accept-language"] == profile.locale
    assert first["locale"] == profile.locale
    assert first["timezone"] == profile.timezone
    assert first["screen"] == list(profile.screen or ())
    assert first["device_pixel_ratio"] == profile.device_scale_factor
    assert first["viewport"] == list(profile.viewport)


def output_directory(config: pytest.Config) -> Path:
    """Next to the gate results when they are written, otherwise ``evidence/browser`` in the repository."""
    results = config.getoption("gate_results")
    if results:
        return Path(results).parent
    return Path(__file__).resolve().parents[3] / "evidence" / "browser"


def write_record(config: pytest.Config, name: str, record: dict[str, Any]) -> Path:
    directory = output_directory(config)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    return path


def live_members(group: int) -> list[int]:
    """PIDs in process group ``group`` that are not zombies."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            state, _, pgrp = (entry / "stat").read_text().rsplit(")", 1)[1].split()[:3]
        except OSError:
            continue
        if int(pgrp) == group and state != "Z":
            found.append(int(entry.name))
    return found


def namespace_members(namespace: str) -> list[int]:
    """PIDs of running processes whose PID namespace is ``namespace`` (a ``pid:[inode]`` link)."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if not entry.name.isdigit() or os.readlink(entry / "ns" / "pid") != namespace:
                continue
            if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                found.append(int(entry.name))
        except OSError:
            continue
    return found


async def wait_until(condition: Callable[[], bool], seconds: float = 20) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.1)
    return True


async def sandbox_evidence(group: int, seconds: float = 10) -> list[str]:
    deadline = time.monotonic() + seconds
    while True:
        problems = sandbox_problems(read_processes(group))
        if not problems or time.monotonic() > deadline:
            return problems
        await asyncio.sleep(0.2)


def rss_bytes(pids: set[int]) -> int:
    """The summed ``VmRSS`` of ``pids``; a process that has gone meanwhile counts as nothing."""
    total = 0
    for pid in pids:
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1]) * 1024
        except OSError:
            continue
    return total


# R-G05: profile consistency and session isolation


@pytest.mark.gate("R-G05")
@pytest.mark.parametrize("presented", ["desktop", "engine", "engine_naming_chrome"])
def test_fixed_profile_identity_is_consistent_across_navigations(presented: str) -> None:
    """A fixed profile's user agent, brands, client hints, language, timezone, screen and viewport persist.

    The page's ``navigator`` and ``Intl`` values and the request headers the server saw agree with the profile at
    the first navigation and after three more: a desktop Chrome's for a profile as it is by default, the headless
    shell's own for one that keeps the engine's identity. An engine profile naming ``Chrome/<major>``, whose
    brands do not follow it, is refused at startup instead, so no session ever presents it.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        version = await engine_version(lab)
        profile = {
            "desktop": FIXED,
            "engine": ENGINE_FIXED,
            "engine_naming_chrome": chrome_profile(version.split(".", 1)[0]),
        }[presented]
        provider, _, controller = lab.hosted_provider([profile])
        try:
            started = await provider.initialize(lifecycle())
            if started.outcome != "completed":
                return {"version": version, "profile": profile, "refused": [i.message for i in started.issues]}
            session = await open_session(provider, profile)
            page = await controller.page(session.handle)
            snapshots = await identities(lab, page)
            await page.close()
            return {"version": version, "profile": profile, "refused": None, "snapshots": snapshots}
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    if presented == "engine_naming_chrome":
        assert result["refused"] is not None
        assert len(result["refused"]) == 1
        assert "the probe rejected browser profiles: chrome: " in result["refused"][0]
        return
    assert result["refused"] is None
    assert_profile_identity(result["snapshots"], result["profile"], result["version"])


SURFACES = """async () => {
  const read = () => ({
    user_agent: navigator.userAgent,
    brands: navigator.userAgentData.brands.map((entry) => entry.brand),
    platform: navigator.userAgentData.platform,
    navigator_platform: navigator.platform,
    languages: Array.from(navigator.languages),
  });
  const source = 'postMessage((' + read.toString() + ')())';
  const started = new Worker(URL.createObjectURL(new Blob([source], {type: 'text/javascript'})));
  const worker = await new Promise((done) => {
    started.onmessage = (event) => done(event.data);
    started.onerror = () => done(null);
    setTimeout(() => done(null), 5000);
  });
  return {...read(), webdriver: navigator.webdriver, worker};
}"""


@pytest.mark.gate("R-G05")
@pytest.mark.parametrize("kept", ["desktop", "engine"])
def test_a_desktop_identity_is_the_same_in_a_cross_site_frame_and_its_worker(kept: str) -> None:
    """A desktop profile shows a desktop Chrome on every surface a site can ask; an engine profile shows the engine.

    A page of one site holds a frame of another. The page, the frame and a dedicated worker each of them starts
    report the same user agent, brands and platform, and the requests for the page and the frame carried them.
    With the desktop identity no surface names a headless product and ``navigator.webdriver`` is false; with the
    engine's identity kept, every surface names ``HeadlessChrome``.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        version = await engine_version(lab)
        profile = FIXED if kept == "desktop" else ENGINE_FIXED
        lab.server.routes.responses["/inner"] = (200, HTML, BLANK)
        outer = f'<!doctype html><title>outer</title><iframe src="{FRAMES_ORIGIN}/inner"></iframe>'.encode()
        provider, _, controller = lab.hosted_provider([profile])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, profile)
            page = await controller.page(session.handle)
            await page.goto(lab.page("/outer", outer), wait_until="load")
            frames = [frame for frame in page.frames if frame.url.startswith(FRAMES_ORIGIN)]
            assert len(frames) == 1, [frame.url for frame in page.frames]
            surfaces = {"page": await page.evaluate(SURFACES), "frame": await frames[0].evaluate(SURFACES)}
            sent = {path: lab.headers(path) for path in ("/outer", "/inner")}
            await page.close()
            return {"version": version, "surfaces": surfaces, "sent": sent}
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    version = result["version"]
    major = version.split(".", 1)[0]
    desktop = kept == "desktop"
    user_agent = CHROME_UA.format(major=major) if desktop else HEADLESS_UA.format(version=version)
    product, other = ("Google Chrome", "HeadlessChrome") if desktop else ("HeadlessChrome", "Google Chrome")
    for name, surface in result["surfaces"].items():
        worker = surface.pop("worker")
        webdriver = surface.pop("webdriver")
        assert worker == surface, name
        assert surface["user_agent"] == user_agent, name
        assert product in surface["brands"], (name, surface["brands"])
        assert other not in surface["brands"], (name, surface["brands"])
        assert (surface["platform"], surface["navigator_platform"]) == ("Linux", "Linux x86_64"), name
        assert surface["languages"][0] == FIXED.locale, name
        assert webdriver is (not desktop), name
    for path, headers in result["sent"].items():
        assert headers["user-agent"] == user_agent, path
        names = [brand for brand, _ in header_brands(headers.get("sec-ch-ua")) or []]
        assert product in names, (path, names)
        assert other not in names, (path, names)


TRAITS = """async () => {
  const context = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const generic = ['monospace', 'sans-serif', 'serif'];
  const probe = 'mmmmmmmmmmlli';
  const width = (font) => { context.font = '72px ' + font; return context.measureText(probe).width; };
  const present = (family) => generic.some((fallback) => width('"' + family + '",' + fallback) !== width(fallback));
  const families = ['Arial', 'Times New Roman', 'Courier New', 'Liberation Sans', 'Noto Sans', 'Noto Sans CJK JP',
    'DejaVu Sans', 'Segoe UI'];
  context.clearRect(0, 0, 300, 150);
  context.font = '64px sans-serif';
  context.fillStyle = '#000';
  context.fillText(String.fromCodePoint(0x1F600), 10, 80);
  const pixels = context.getImageData(0, 0, 120, 120).data;
  let colored = 0;
  for (let i = 0; i < pixels.length; i += 4) {
    if (pixels[i + 3] > 0 && Math.max(pixels[i], pixels[i + 1], pixels[i + 2]) > 60) colored += 1;
  }
  const gl = document.createElement('canvas').getContext('webgl');
  const info = gl && gl.getExtension('WEBGL_debug_renderer_info');
  const started = new Worker(URL.createObjectURL(
    new Blob(['postMessage(navigator.hardwareConcurrency)'], {type: 'text/javascript'})));
  const worker = await new Promise((done) => {
    started.onmessage = (event) => done(event.data);
    started.onerror = () => done(null);
    setTimeout(() => done(null), 5000);
  });
  return {
    fonts: families.filter(present),
    emoji_colored_pixels: colored,
    screen: [screen.width, screen.height],
    window: [innerWidth, innerHeight],
    processors: navigator.hardwareConcurrency,
    worker_processors: worker,
    device_memory: navigator.deviceMemory,
    plugins: navigator.plugins.length,
    pdf_viewer: navigator.pdfViewerEnabled,
    chrome_object: typeof window.chrome,
    notification: Notification.permission,
    webgl_renderer: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : null,
  };
}"""
PLAIN = BrowserProfile("plain", "chromium", (1280, 720), locale="en-GB", timezone="Europe/Stockholm")
TWO_PROCESSORS = dataclasses.replace(PLAIN, profile_id="two", hardware_concurrency=2)
CJK_FONTS = Path("/usr/share/fonts/opentype/noto")


@pytest.mark.gate("R-G05")
def test_a_desktop_profile_has_common_fonts_a_desktop_screen_and_a_limited_processor_count(
    pytestconfig: pytest.Config,
) -> None:
    """What a page can measure of a default profile is that of an ordinary desktop, where the image provides it.

    Arial resolves to an installed font with its metrics, Liberation and Noto are present, an emoji is drawn in
    color, and Chinese, Japanese and Korean fonts are present when the image was built with them. The screen is a
    desktop's and larger than the window. The page and a worker of it report the same processor count, at most
    eight, or the number the profile names. The measured traits are recorded, the ones this test does not judge
    included.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, _, controller = lab.hosted_provider([PLAIN, TWO_PROCESSORS])
        measured = {}
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            for profile in (PLAIN, TWO_PROCESSORS):
                session = await open_session(provider, profile)
                page = await controller.page(session.handle)
                await page.goto(lab.page(f"/headers/traits-{profile.profile_id}"))
                measured[profile.profile_id] = await page.evaluate(TRAITS)
                await page.close()
            return measured
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    write_record(pytestconfig, "browser-traits.json", result)
    plain = result["plain"]
    assert {"Arial", "Times New Roman", "Courier New", "Liberation Sans", "Noto Sans", "DejaVu Sans"} <= set(
        plain["fonts"]
    )
    assert "Segoe UI" not in plain["fonts"]
    assert plain["emoji_colored_pixels"] > 0
    if CJK_FONTS.is_dir():
        assert "Noto Sans CJK JP" in plain["fonts"]
    assert plain["screen"] == [1920, 1080]
    assert plain["window"] == [1280, 720]
    available = len(os.sched_getaffinity(0))
    assert plain["processors"] == plain["worker_processors"] == min(8, available)
    assert result["two"]["processors"] == result["two"]["worker_processors"] == min(2, available)


@pytest.mark.gate("R-G05")
def test_randomized_profile_stays_the_one_selected_for_the_session_lifetime() -> None:
    """A randomized selection comes from the allowed profiles, and the session keeps it after navigations.

    Selections made for later sessions while it is open do not change it.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        version = await engine_version(lab)
        provider, _, controller = lab.hosted_provider([FIXED, OTHER], selection="randomized")
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            selected = provider.profile_selection(None)
            session = await open_session(provider, selected)
            page = await controller.page(session.handle)
            before = await identities(lab, page)
            later = [provider.profile_selection(None).profile_id for _ in range(8)]
            after = await identities(lab, page, first=NAVIGATIONS + 1)
            await page.close()
            return {
                "version": version,
                "selected": selected,
                "session_profile": session.profile_id,
                "later": later,
                "snapshots": before + after,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["selected"] in (FIXED, OTHER)
    assert result["session_profile"] == result["selected"].profile_id
    assert set(result["later"]) <= {FIXED.profile_id, OTHER.profile_id}
    assert_profile_identity(result["snapshots"], result["selected"], result["version"])


STORE = b"""<!doctype html><title>store</title><script>
window.store = async () => {
  document.cookie = 'grenslan=session-a; Max-Age=3600; Secure; SameSite=Lax';
  localStorage.setItem('grenslan', 'session-a');
  const first = await (await fetch('/cached')).text();
  const second = await (await fetch('/cached')).text();
  return {first, second};
};
window.look = async () => ({
  cookie: document.cookie,
  stored: localStorage.getItem('grenslan'),
  storedKeys: localStorage.length,
  cached: await (await fetch('/cached')).text(),
});
</script>"""


@pytest.mark.gate("R-G05")
def test_independent_sessions_share_no_cookies_storage_or_cache() -> None:
    """A cookie, localStorage entry and cached response set in one session are absent from another.

    The second session's request carries no cookie and its page sees none, while the first session's next request
    carries the cookie. No session has an HTTP cache to share: the write guard intercepts every request, and Chromium
    serves nothing from its cache while requests are intercepted, so every fetch of the cacheable path reaches the
    server, the first session's own repeat included. The two sessions run in different PID namespaces with different
    egress proxies.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.page("/cached", b"cached body", [("Content-Type", "text/plain"), ("Cache-Control", "max-age=3600")])
        provider, engine, controller = lab.hosted_provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            first = await open_session(provider, FIXED)
            second = await open_session(provider, FIXED)
            workers = [worker_of(engine, first.handle), worker_of(engine, second.handle)]

            page_a = await controller.context(first.handle).new_page()
            await page_a.goto(lab.page("/a/1", STORE))
            stored = await page_a.evaluate("window.store()")
            fetched_by_a = lab.count("/cached")
            await page_a.goto(lab.page("/a/2", STORE))
            cookie_on_a = lab.headers("/a/2").get("cookie")
            seen_by_a = await page_a.evaluate("window.look()")
            fetched_after_a = lab.count("/cached")

            page_b = await controller.context(second.handle).new_page()
            await page_b.goto(lab.page("/b/1", STORE))
            cookie_on_b = lab.headers("/b/1").get("cookie")
            seen_by_b = await page_b.evaluate("window.look()")
            fetched_after_b = lab.count("/cached")
            cookies_of_b = await controller.context(second.handle).cookies()
            return {
                "stored": stored,
                "fetched_by_a": fetched_by_a,
                "cookie_on_a": cookie_on_a,
                "seen_by_a": seen_by_a,
                "fetched_after_a": fetched_after_a,
                "cookie_on_b": cookie_on_b,
                "seen_by_b": seen_by_b,
                "fetched_after_b": fetched_after_b,
                "cookies_of_b": cookies_of_b,
                "namespaces": [worker.pid_namespace for worker in workers],
                "proxies": [str(worker.directory / "egress.sock") for worker in workers],
                "proxies_exist": [(worker.directory / "egress.sock").is_socket() for worker in workers],
                "worker_ids": [worker.worker_id for worker in workers],
                "same_context": controller.context(first.handle) is controller.context(second.handle),
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    # Positive controls: within the first session the state exists. Its repeat fetch is not cached either.
    assert result["stored"] == {"first": "cached body", "second": "cached body"}
    assert result["fetched_by_a"] == 2
    assert result["cookie_on_a"] == "grenslan=session-a"
    assert result["seen_by_a"] == {
        "cookie": "grenslan=session-a",
        "stored": "session-a",
        "storedKeys": 1,
        "cached": "cached body",
    }
    assert result["fetched_after_a"] == 3
    # The second session sees none of it.
    assert result["cookie_on_b"] is None
    assert result["seen_by_b"] == {"cookie": "", "stored": None, "storedKeys": 0, "cached": "cached body"}
    assert result["fetched_after_b"] == 4
    assert result["cookies_of_b"] == []
    namespaces, proxies = result["namespaces"], result["proxies"]
    assert None not in namespaces
    assert namespaces[0] != namespaces[1]
    assert proxies[0] != proxies[1]
    assert result["proxies_exist"] == [True, True]
    assert result["worker_ids"][0] != result["worker_ids"][1]
    assert result["same_context"] is False


@pytest.mark.gate("R-G05")
def test_probe_rejects_a_user_agent_that_chromium_does_not_present_consistently(pytestconfig: pytest.Config) -> None:
    """A ``Chrome/<major>`` profile is accepted only if Chromium's brands and client hints follow it.

    The identity a real context presents with that user agent is observed independently of the provider; the
    provider is ready exactly when that identity is consistent, and otherwise unavailable, naming the profile.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        major = await engine_major(lab)
        profile = chrome_profile(major)
        async with HostedWorker(
            WorkerSettings(trust_anchors=(lab.tls.ca_file,)), POLICY, resolver=lab.resolver
        ) as browser:
            context = await browser.new_context(user_agent=profile.user_agent, locale=profile.locale)
            page = await context.new_page()
            observed = await identity(lab, page, 0)
            await context.close()
        provider, _, _ = lab.provider([FIXED, profile])
        try:
            started = await provider.initialize(lifecycle())
        finally:
            await provider.shutdown(lifecycle())
        return {
            "major": major,
            "user_agent": profile.user_agent,
            "observed": observed,
            "outcome": started.outcome,
            "issues": [issue.message for issue in started.issues],
        }

    result = in_lab(scenario)
    observed, major = result["observed"], result["major"]
    brands = observed["brands"] or []
    follows = (
        observed["user_agent"] == result["user_agent"]
        and observed["platform"] == "Linux"
        and any(version.split(".", 1)[0] == major for _, version in brands)
        and not any(name == "HeadlessChrome" for name, _ in brands)
    )
    write_record(
        pytestconfig,
        "user-agent-consistency.json",
        {
            "engine_major": major,
            "user_agent": result["user_agent"],
            "observed": observed,
            "brands_follow_the_user_agent": follows,
            "provider_outcome": result["outcome"],
            "provider_issues": result["issues"],
        },
    )
    if follows:
        assert result["outcome"] == "completed", result["issues"]
    else:
        assert result["outcome"] == "failed"
        assert len(result["issues"]) == 1
        assert "the probe rejected browser profiles: chrome: " in result["issues"][0]
        assert "fixed:" not in result["issues"][0]


# Session lifecycle


@pytest.mark.gate("R-G23")
def test_close_ends_the_worker_s_pid_namespace() -> None:
    """Closing a session leaves no process in its worker's PID namespace or process groups, and no directory."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, engine, controller = lab.hosted_provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            worker = worker_of(engine, session.handle)
            namespace = worker.pid_namespace
            assert namespace is not None
            groups = [worker.process_group, worker.browser_process_group]
            page = await controller.context(session.handle).new_page()
            await page.goto(lab.page("/page"))
            running = len(namespace_members(namespace))
            closed = await provider.close_session(session.handle, execution())
            again = await provider.close_session(session.handle, execution())
            gone = await wait_until(
                lambda: (
                    not namespace_members(namespace)
                    and not any(live_members(group) for group in groups if group is not None)
                )
            )
            return {
                "running": running,
                "closed": closed.value,
                "again": again.value,
                "gone": gone,
                "left": namespace_members(namespace),
                "directory_left": worker.directory.exists(),
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["running"] >= 2
    assert result["closed"].state == "closed"
    assert result["again"] == result["closed"]
    assert result["gone"] is True, result["left"]
    assert result["directory_left"] is False


@pytest.mark.gate("R-G23")
def test_killing_the_browser_marks_the_session_interrupted() -> None:
    """A browser killed from outside ends its session interrupted; it is not relaunched and nothing is left."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, engine, _ = lab.provider([FIXED])
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            worker = worker_of(engine, session.handle)
            namespace = worker.pid_namespace
            group = worker.browser_process_group
            assert namespace is not None
            assert group is not None
            before = set(live_browsers())
            os.killpg(group, signal.SIGKILL)
            ended = await wait_until(lambda: session.handle not in provider._sessions)
            final = await provider.close_session(session.handle, execution())
            gone = await wait_until(lambda: not namespace_members(namespace))
            relaunched = sorted(set(live_browsers()) - before)
            return {
                "ended": ended,
                "final": final.value,
                "engine_holds_it": session.handle in engine._sessions,
                "gone": gone,
                "relaunched": relaunched,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["ended"] is True
    assert result["final"].state == "interrupted"
    assert result["engine_holds_it"] is False
    assert result["gone"] is True
    assert result["relaunched"] == []


# R-G23: the registered reference Chromium


def registry_config() -> dict[str, Any]:
    """Configuration with an enabled ``browser`` provider over the public web, using only defaults for trust."""
    data = connected_config()
    # Only the browser provider is under test; the fixture's other providers name test-only implementations.
    data["providers"] = {}
    data["routing"] = {family: [] for family in data["routing"]}
    data["network_scopes"]["browser_web"] = {"public_web": True, "allow_outbound_http": False, "destinations": []}
    data["disclosure_scopes"]["browser_pages"] = {
        "allow_query": False,
        "allow_document_content": False,
        "allow_images": False,
        "allow_credentials": False,
        "allow_external": True,
    }
    data["browser_profiles"] = {
        "desktop": {
            "engine": "chromium",
            "viewport": {"width": 1280, "height": 800},
            "locale": "en-US",
            "timezone": "UTC",
        },
    }
    data["providers"]["browser"] = {
        "family": "browser",
        "implementation": "browser",
        "enabled": True,
        "network_scope": "browser_web",
        "disclosure_scope": "browser_pages",
        "limits": {"max_temp_bytes": 64 * 1024 * 1024},
        "browser": browser_settings(allowed=["desktop"], max_sessions=1),
    }
    data["routing"]["browser"] = ["browser"]
    return data


def registered(
    lab: Lab, data: dict[str, Any] | None = None, secrets: SecretStore | None = None
) -> tuple[BrowserProvider, BrowserProfile]:
    registry = builtin_registry()
    config = validate_provider_config(data or registry_config(), registry.specs())
    provider, description = registry.create("browser", config, secrets, resolver=lab.resolver)
    assert isinstance(provider, BrowserProvider)
    assert [capability.capability for capability in description.capabilities] == [
        "browser.session",
        "browser.navigate",
        "browser.observe",
        "browser.interact",
        "browser.screenshot",
    ]
    return provider, provider.profile_selection(None)


@pytest.mark.gate("R-G23")
def test_registered_provider_starts_sandboxed_chromium_via_registry() -> None:
    """The provider created from configuration probes ready, and its session's Chromium runs sandboxed.

    Readiness requires the probe's worker start, which checks the sandbox and fails closed; the session's own
    browser processes are checked again from outside.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, profile = registered(lab)
        try:
            with refusal_log() as log:
                started = await provider.initialize(lifecycle())
                identity_page_requests = [r.host for r in log.refusals]
            health = await provider.health(lifecycle())
            session = await open_session(provider, profile)
            worker = worker_of(provider._engine, session.handle)
            assert worker.browser_process_group is not None
            # A renderer exists only while a page is open; the registry's scope refuses the lab page, but the
            # navigation opens the session's page, which shows the browser's error page.
            await provider.navigate(Navigation(session.handle, lab.page("/blank"), "load"), execution())
            problems = await sandbox_evidence(worker.browser_process_group)
            renderers = sum(p.kind == "renderer" for p in read_processes(worker.browser_process_group))
            return {
                "outcome": started.outcome,
                "issues": [issue.message for issue in started.issues],
                "health": health.state,
                "probe_seconds": provider.probe_startup_seconds,
                "problems": problems,
                "renderers": renderers,
                "anchors": provider._engine._settings.trust_anchors,
                "proxy_refusals_during_probe": identity_page_requests,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["outcome"] == "completed", result["issues"]
    assert result["health"] == "ready"
    assert result["probe_seconds"] is not None
    assert result["probe_seconds"] > 0
    assert result["problems"] == []
    assert result["renderers"] >= 1
    assert result["anchors"] == ()
    # The probe's identity page is served inside the browser; no request for it reaches the egress proxy.
    assert result["proxy_refusals_during_probe"] == []


@pytest.mark.gate("R-G23")
def test_registered_provider_session_cannot_reach_a_forbidden_destination() -> None:
    """A page in a session of the provider created from configuration cannot load a private address.

    The navigation fails, the session's egress proxy records the refusal and the sentinel at that address is never
    contacted, although the scope admits the public web.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, profile = registered(lab)
        port = lab.watch.endpoint(FORBIDDEN)[1]
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, profile)
            worker = worker_of(provider._engine, session.handle)
            with refusal_log() as log:
                navigated = await provider.navigate(
                    Navigation(session.handle, f"https://{FORBIDDEN}:{port}/", "load"), execution()
                )
                error = None if navigated.outcome == "completed" else navigated.outcome
                refusals = await log.wait_for(FORBIDDEN)
            return {
                "error": error,
                "refusals": [(r.worker, r.scheme, r.port) for r in refusals],
                "worker": worker.worker_id,
                "port": port,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["error"] is not None
    assert result["refusals"]
    assert set(result["refusals"]) == {(result["worker"], "tunnel", result["port"])}


# Measurement


@pytest.mark.gate("R-G23")
def test_measure_session_startup_and_memory(pytestconfig: pytest.Config) -> None:
    """Records each of five sequential sessions' creation time and its worker's resident memory on about:blank."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, engine, controller = lab.hosted_provider([FIXED], max_sessions=1)
        sessions = []
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            for _ in range(MEASURED_SESSIONS):
                began = time.monotonic()
                session = await open_session(provider, FIXED)
                startup = time.monotonic() - began
                worker = worker_of(engine, session.handle)
                page = await controller.context(session.handle).new_page()
                await page.goto("about:blank")
                assert worker.pid_namespace is not None
                pids = set(namespace_members(worker.pid_namespace))
                for group in (worker.process_group, worker.browser_process_group):
                    if group is not None:
                        pids.update(live_members(group))
                sessions.append({"startup_seconds": startup, "rss_bytes": rss_bytes(pids), "processes": len(pids)})
                await page.close()
                closed = await provider.close_session(session.handle, execution())
                assert closed.value is not None
                assert closed.value.state == "closed"
            return {
                "browser_version": await engine_version(lab),
                "probe_startup_seconds": provider.probe_startup_seconds,
                "sessions": sessions,
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    startups = [session["startup_seconds"] for session in result["sessions"]]
    rss = [session["rss_bytes"] for session in result["sessions"]]
    record = {
        **result,
        "measured": (
            "create_session wall time, and summed VmRSS of the worker's launcher and every process in its PID "
            "namespace with one about:blank page open; the egress proxy runs in the service process and is not "
            "included"
        ),
        "startup_seconds": {"median": statistics.median(startups), "max": max(startups)},
        "rss_bytes": {"median": statistics.median(rss), "max": max(rss)},
    }
    path = write_record(pytestconfig, "provider-measurements.json", record)
    assert path.is_file()
    assert len(result["sessions"]) == MEASURED_SESSIONS
    assert all(seconds > 0 for seconds in startups), startups
    assert all(size > 0 for size in rss), rss


def lab_scope_config(*, private_ca_ref: str | None) -> dict[str, Any]:
    """``registry_config()`` with a scope listing only the lab's HTTPS origin, and optionally a private CA."""
    data = registry_config()
    data["network_scopes"]["browser_web"] = {
        "public_web": False,
        "allow_outbound_http": False,
        "destinations": [{"scheme": "https", "host": "allowed.test", "port": PORT}],
    }
    if private_ca_ref is not None:
        data["providers"]["browser"]["browser"]["private_ca_ref"] = private_ca_ref
    return data


def lab_secrets(lab: Lab, work: Path) -> SecretStore:
    """A secrets directory holding the lab's CA certificate as ``lab-ca``."""
    directory = work / "secrets"
    directory.mkdir()
    directory.chmod(0o700)
    (directory / "lab-ca").write_bytes(lab.tls.ca_file.read_bytes())
    (directory / "lab-ca").chmod(0o400)
    return SecretStore(directory)


@pytest.mark.gate("R-G06")
def test_a_registered_provider_trusts_its_private_ca() -> None:
    """A page served with a certificate from the approved private CA loads in a session of the provider."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="grenslan-ca-secrets-") as work:
            secrets = lab_secrets(lab, Path(work))
            provider, profile = registered(lab, lab_scope_config(private_ca_ref="lab-ca"), secrets)
            try:
                started = await provider.initialize(lifecycle())
                assert started.outcome == "completed", started.issues
                session = await open_session(provider, profile)
                loaded = await provider.navigate(Navigation(session.handle, lab.page("/ca"), "load"), execution())
                return {"outcome": loaded.outcome, "seen": lab.count("/ca")}
            finally:
                await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result == {"outcome": "completed", "seen": 1}


@pytest.mark.gate("R-G06")
def test_a_provider_initialized_again_after_a_failure_serves_and_keeps_one_private_ca_copy() -> None:
    """The first initialization finds no CA secret; once it exists, further initializations succeed (PC-010)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="grenslan-ca-secrets-") as work:
            secrets = lab_secrets(lab, Path(work))
            held = Path(work) / "held"
            (Path(work) / "secrets" / "lab-ca").rename(held)
            provider, profile = registered(lab, lab_scope_config(private_ca_ref="lab-ca"), secrets)
            try:
                failed = await provider.initialize(lifecycle())
                held.rename(Path(work) / "secrets" / "lab-ca")
                outcomes = [(await provider.initialize(lifecycle())).outcome for _ in range(2)]
                copies = list(Path(tempfile.gettempdir()).glob("grenslan-browser-ca-*/private-ca.pem"))
                session = await open_session(provider, profile)
                loaded = await provider.navigate(Navigation(session.handle, lab.page("/ca"), "load"), execution())
                return {
                    "failed": failed.outcome,
                    "repeated": outcomes,
                    "copies": len(copies),
                    "outcome": loaded.outcome,
                }
            finally:
                await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result == {"failed": "failed", "repeated": ["completed", "completed"], "copies": 1, "outcome": "completed"}


@pytest.mark.gate("R-G06")
def test_without_the_private_ca_the_lab_certificate_is_refused() -> None:
    """The same page is refused with a certificate error, and the server sees no request for it."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, profile = registered(lab, lab_scope_config(private_ca_ref=None))
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, profile)
            loaded = await provider.navigate(Navigation(session.handle, lab.page("/ca"), "load"), execution())
            return {
                "outcome": loaded.outcome,
                "codes": [issue.code for issue in loaded.issues],
                "seen": lab.count("/ca"),
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    # The certificate error is a failed retrieval; the page's server never sees the request.
    assert (result["outcome"], result["seen"]) == ("failed", 0), result["codes"]
