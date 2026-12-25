"""The Playwright controller: one browser context per engine handle, built from the session's profile.

The controller runs inside a browser worker, in its controller host
(``grenslan.browser.host``, AD-437); it asks its engine for the connected
browser of a handle and creates exactly one context on it. Client hints,
platform and brands are never rewritten: the context options carry only the
profile properties Playwright applies natively, and ``identity`` reports what
a real page observes so callers can check it.

``navigate`` drives the one page a handle has, created on its first
navigation; popups and new windows are closed as they open and reported on
the next navigation. Readiness is waited for only until the navigation
deadline, the request's deadline capped by ``navigation_timeout_s``. A
navigation whose ``context.cancellation`` is requested stops waiting at once
and answers ``cancelled``; the page stays the session's page, and the
browser's own load of it is replaced by the session's next navigation. A refused
destination is named from the instance's ``NetworkPolicy`` over every
main-frame hop, because the worker's egress proxy, the only enforcement,
answers every refused or failed tunnel to Chromium the same way. Issue
messages never carry Playwright's error text, which can name internal
addresses or the proxy.

The page's title is read by a fixed function in an isolated world of the main
frame and cut there to ``TITLE_CHARS`` code points, never with ``page.title()``,
which would transfer the whole ``document.title``. Every page address the
controller takes from Playwright (the page's URL, the main frame's and each
main-frame hop's) is checked against ``MAX_URL_CHARS`` before it is used or
passed on; a navigation or observation that meets a longer one fails
``retrieval_failed`` without the address. Playwright's own channel still carries
such data into this process before these checks run.

``observe`` reads the page through the fixed ``EXTRACTION_SCRIPT``, run over
one CDP session in an isolated JavaScript world of the main frame
(``Page.createIsolatedWorld``), never in the page's own world, so the page
cannot redefine the built-ins the extraction calls. The extraction wraps each
listed element in a plain object of the isolated world, and the element's
handle is that wrapper's remote object ID: the CDP replies that name a wrapper
describe it only as "Object", so no reply carries the element's attributes, id,
class list or text, and no DOM command is ever sent. The wrappers live in
their own object group (``ELEMENT_GROUP``) of the extraction's CDP session,
which is kept, under element handle IDs, until the session's next page state
replaces them or the session is detached; then the group is released and the
CDP session detached. A wrapper from a world the page has since destroyed is
stale. The extraction's other remote objects are released before ``observe``
answers, and a CDP session that holds no handle is detached. The main frame
is named by the page target's ID (``Target.getTargetInfo``), whose reply the
browser bounds, never by the frame tree, which carries every frame's name and
URL. ``dom`` is serialized in an isolated world as well (``DOM_SERIALIZE_SCRIPT``), held
there as one string and read out in slices; ``screenshot`` is taken with Playwright's ``screenshot``, which runs no
page-controlled code. Both are staged through the context's resources. Open shadow roots are read as part of the
page (``observation``). Whether the page has content in closed shadow roots is always undetermined, because they
cannot be located with CDP replies bounded independently of the page, so the document's nodes are never read over
CDP.

The page's content frames, those shown in its document, are read too (``_read_frames``): each in an isolated world
of its own document, through the page's CDP session, which reports every frame's document with bounded replies
(``Runtime.enable``) rather than through the frame tree. A frame's text, headings and links are returned labeled
with its address, never merged into the page's; its elements are never listed; its DOM is staged on its own.
Content frames past ``MAX_FRAMES`` or ``MAX_FRAME_DEPTH``, and those that could not be read, are named by origin in
an issue; those whose document did not load are counted and logged.
A page that has left the web (``about:blank``, a ``blob:`` or an error page, after navigating itself) is not
observed. Observation has the same deadline and cancellation as navigation.

A navigation or an action owns the downloads it starts, popups' included (``downloads.ActionDownloads``): the
context announces every page's downloads, and those that start between the call's input and the end of its settling
belong to it. Before the input, the worker's egress allowance is renewed to the page allowance (``max_action_bytes``)
plus the call's download limit, and the requests a download is traced back through are forgotten. The downloads are
waited for until just before the call's deadline (``DOWNLOAD_RESERVE_S``), not the navigation timeout, and kept
through the call's ``DownloadAccess``; a popup the call opened is closed only once they are settled. A
navigation whose target is a download leaves the session's document and page state as they were. A download that
starts while no call is running is discarded and reported, by origin, with the next action's or observation's
refused requests.

A page whose renderer crashed is lost, as is one whose browser disconnected: the page's ``crash`` event is
recorded, a navigation or observation in progress stops waiting and answers ``interrupted`` at once, and so does
every later one. A crashed renderer answers nothing more, so waiting for it would only end at the deadline.

Playwright is imported only for type checking, so this module imports
without the optional ``browser`` extra.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import logging
import re
import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from urllib.parse import urlsplit

import anyio

from grenslan.browser.downloads import ActionDownloads, RequestLog
from grenslan.browser.navigation import refused_hop, remaining
from grenslan.browser.observation import (
    COLLECT_LIMIT,
    DOM_SERIALIZE_SCRIPT,
    DOM_SIZE_SCRIPT,
    DOM_SLICE_SCRIPT,
    DOM_SLICE_UNITS,
    ELEMENT_SCRIPT,
    EXTRACTION_SCRIPT,
    FRAME_PLACE_SCRIPT,
    FRAME_SRC_CHARS,
    GEOMETRY_SCRIPT,
    MAX_FRAME_DEPTH,
    MAX_FRAMES,
    PROBE_READ_SCRIPT,
    PROBE_SCRIPT,
    Clip,
    Extraction,
    FramePlace,
    PageGeometry,
    Rect,
    bounded_clip,
    capture_clip,
    embedded_addresses,
    has_open_shadow_root,
    has_unread_shadow_content,
    parse_box,
    parse_extraction,
    parse_facts,
    parse_frame_place,
    parse_geometry,
    region_rect,
    screenshot_clip,
    visible_part,
)
from grenslan.browser.profiles import ObservedIdentity, desktop_override, is_desktop, presented_screen
from grenslan.browser.write_guard import Refusal, WriteGuard, origin_of, summary
from grenslan.network.policy import NetworkPolicy, parse_origin
from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    BrowserDownload,
    BrowserPage,
    BrowserProfile,
    BrowserRepresentation,
    BrowserSession,
    BrowserSessionRequest,
    Click,
    Element,
    ElementFacts,
    EngineHandle,
    Fill,
    FillLogin,
    FrameContent,
    Heading,
    Identifier,
    InteractionRequest,
    InteractionResult,
    Issue,
    IssueCode,
    Link,
    Locator,
    Navigation,
    Observation,
    ObservationRequest,
    Outcome,
    Press,
    ProviderExecutionContext,
    ProviderResult,
    Screenshot,
    ScreenshotRequest,
    Scroll,
    Select,
    StagedResource,
)
from grenslan.providers.effects import Allowed, decode_effect_handle
from grenslan.retrieval.cache_control import is_no_store, is_private_response
from grenslan.retrieval.challenges import signal_header_values
from grenslan.retrieval.status import parse_retry_after_ms
from grenslan.search.urls import MAX_URL_CHARS

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import (
        Browser,
        BrowserContext,
        CDPSession,
        Download,
        Frame,
        Page,
        Request,
        Response,
        Route,
        WebSocketRoute,
    )


class ControllerEngine(Protocol):
    """What the controller needs of its engine: a handle's browser and downloads directory, and its worker's egress
    allowance, which the service's egress proxy keeps."""

    def browser(self, handle: str) -> Browser: ...
    def downloads_directory(self, handle: str) -> Path: ...
    async def renew_egress(self, handle: str, allowance: int) -> None: ...
    async def egress_remaining(self, handle: str) -> int: ...


CONTROLLER_ID = "playwright"
# The operator's per-action download count, and the page traffic one action may make through the worker's egress
# proxy, when the configuration does not set them.
DEFAULT_MAX_DOWNLOADS_PER_ACTION = 8
DEFAULT_MAX_ACTION_BYTES = 256 * 1024**2
SUPPORTED_ENGINES = frozenset({"chromium"})
SUPPORTED_PROFILE_PROPERTIES = (
    "viewport",
    "screen",
    "device_scale_factor",
    "user_agent",
    "locale",
    "timezone",
    "identity",
    "hardware_concurrency",
)

# navigator.userAgentData exists only in a secure context, which about:blank is not. Identity is therefore read
# on a page under a loopback name (RFC 6761), which is a secure context without TLS, that the browser serves to
# itself. No request leaves it: for an https name a browser may open a connection before the page is served.
IDENTITY_URL = "http://identity.localhost/"
# The empty icon keeps the browser from asking the reserved name for a favicon, a request no route can answer.
_IDENTITY_PAGE = '<!doctype html><title>identity</title><link rel="icon" href="data:,">'

logger = logging.getLogger(__name__)

# What the identity page reads about the browser, in the page and again in a dedicated worker it starts, so that a
# persona can be checked to look the same in both. The worker's reading is null when it cannot be had within
# IDENTITY_WORKER_MS.
IDENTITY_WORKER_MS = 5000
_IDENTITY_READ = (
    "() => ({ua: navigator.userAgent, data: navigator.userAgentData ? "
    "{brands: navigator.userAgentData.brands.map((b) => ({brand: b.brand, version: b.version})), "
    "platform: navigator.userAgentData.platform, mobile: navigator.userAgentData.mobile} : null, "
    "navigator_platform: navigator.platform, languages: Array.from(navigator.languages), "
    "time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone, processors: navigator.hardwareConcurrency})"
)
_IDENTITY_SCRIPT = (
    "async () => { const read = " + _IDENTITY_READ + "; let worker = null; try {"
    " const source = 'postMessage((' + read.toString() + ')())';"
    " const url = URL.createObjectURL(new Blob([source], {type: 'text/javascript'}));"
    " const started = new Worker(url);"
    " worker = await Promise.race(["
    "  new Promise((done) => { started.onmessage = (e) => done(e.data); started.onerror = () => done(null); }),"
    f"  new Promise((done) => setTimeout(() => done(null), {IDENTITY_WORKER_MS}))]);"
    " started.terminate(); } catch (e) { worker = null; }"
    " return {...read(), worker: worker, webdriver: navigator.webdriver}; }"
)
# What the engine reports of itself before any override, from which a desktop identity is derived.
_NATIVE_IDENTITY_SCRIPT = (
    "async () => { const data = navigator.userAgentData; const high = await data.getHighEntropyValues("
    "['architecture', 'bitness', 'fullVersionList', 'model', 'platformVersion', 'wow64']);"
    " return {...high, brands: data.brands.map((b) => ({brand: b.brand, version: b.version})),"
    " platform: data.platform, mobile: data.mobile}; }"
)
# The longest a desktop identity's override may take to reach a page or a worker of it.
IDENTITY_APPLY_S = 5.0


# Selector readiness never goes through Playwright's selector engines: the selector is standard CSS, passed as an
# argument to these fixed functions and parsed by the browser in the page's main frame.
_SELECTOR_VALID = "(s) => { try { document.querySelector(s); return true } catch { return false } }"
_SELECTOR_MATCHES = "(s) => document.querySelector(s) !== null"
_LOAD_STATES: dict[str, Literal["domcontentloaded", "load"]] = {"dom_ready": "domcontentloaded", "load": "load"}
# How often selector readiness is polled, in milliseconds.
SELECTOR_POLL_MS = 100
# The part of the navigation deadline kept back from the readiness wait for reading the title: at most this many
# seconds and at most TITLE_RESERVE_SHARE of the time left.
TITLE_RESERVE_S = 0.5
TITLE_RESERVE_SHARE = 0.1
# The longest wait for a document response's header lines.
SIGNAL_HEADERS_WAIT_S = 0.5
# An action's downloads are waited for and read until this much before the call's deadline (at most this many
# seconds and at most DOWNLOAD_RESERVE_SHARE of the time left), so the action still answers with its page and the
# downloads it did not keep before the core stops waiting for it.
DOWNLOAD_RESERVE_S = 1.0
DOWNLOAD_RESERVE_SHARE = 0.1
# The time an observation keeps after reading its frames, so that a frame that is slow to read never makes the
# page's own answer late: the lesser of FRAME_RESERVE_S and FRAME_RESERVE_SHARE of the time left when frames start.
FRAME_RESERVE_S = 1.0
FRAME_RESERVE_SHARE = 0.25
WEB_SCHEMES = frozenset({"http", "https"})
# After a failed load Chromium commits its own error page to the main frame, after the navigation has already been
# reported failed. A navigation started before that commit is interrupted by it, so a failed navigation waits for the
# commit, at most this many seconds and never past its deadline.
ERROR_PAGE_PREFIX = "chrome-error:"
# After an action, the page is given this long to start a navigation or change before its effect is read.
SETTLE_S = 0.5
LOGIN_SCREENSHOT_MESSAGE = "a screenshot is not taken while a login typed into the page is on it"
LOGIN_DOM_MESSAGE = "the DOM is not captured while a login typed into the page is on it"
UNCERTAIN_MESSAGE = "the action's effect is uncertain: {reason}"
STALE_STATE_MESSAGE = "the page state is no longer the session's current page state"
STALE_ELEMENT_MESSAGE = "the element is no longer the one observed; observe the page again"
COVERED_MESSAGE = "the element is not visible at its position, or another element covers it"
UNFOCUSED_MESSAGE = "the element could not be focused"
UNCHOSEN_MESSAGE = "the option could not be chosen"
LOGIN_ORIGIN_MESSAGE = "the page is not on the login's origin"
# The keys an action may press: Playwright's key name -> (DOM key, DOM code, virtual key code, text typed).
KEYS: dict[str, tuple[str, str, int, str]] = {
    "Enter": ("Enter", "Enter", 13, "\r"),
    "Tab": ("Tab", "Tab", 9, ""),
    "Escape": ("Escape", "Escape", 27, ""),
    "ArrowUp": ("ArrowUp", "ArrowUp", 38, ""),
    "ArrowDown": ("ArrowDown", "ArrowDown", 40, ""),
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", "ArrowRight", 39, ""),
    "PageUp": ("PageUp", "PageUp", 33, ""),
    "PageDown": ("PageDown", "PageDown", 34, ""),
    "Home": ("Home", "Home", 36, ""),
    "End": ("End", "End", 35, ""),
    "Space": (" ", "Space", 32, " "),
}
# Date and time fields take no typed text; their value is set, with the events typing would fire.
_SET_INPUT_TYPES = frozenset({"date", "datetime-local", "month", "week", "time"})
_WHEEL = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}
ERROR_PAGE_WAIT_S = 1.0
POPUP_MESSAGE = "the page opened a popup window, which was closed; a browser session has one page"
POPUP_DOWNLOAD_MESSAGE = "a new page opened by the action was closed after its download was captured"
# The isolated world the extraction runs in, the CDP object group its remote objects are held in, and the group
# that holds the wrappers of the listed elements, kept while they are the current page state's handles.
OBSERVE_WORLD = "grenslan-observe"
OBJECT_GROUP = "grenslan-observe"
ELEMENT_GROUP = "grenslan-elements"
# How long each cleanup call of an observation (releasing its objects, detaching its CDP session) may take; the
# browser drops a detached session's objects anyway.
CDP_CLEANUP_S = 1.0
UNREAD_FRAMES_MESSAGE = "content in frames was not observed: {origins}"
# An issue or log line names at most this many origins.
MAX_ORIGINS_NAMED = 16
# Runtime.enable's context reports are kept for at most this many frames.
FRAME_DOCUMENTS_MAX = 4096
SHADOW_UNREAD_MESSAGE = "content in open shadow roots beyond the read limit was not observed"
# The screenshot is staged in chunks of this many bytes; the DOM goes in slices of DOM_SLICE_UNITS units.
STAGE_CHUNK_BYTES = 64 * 1024
DOM_FAILED_MESSAGE = "the dom could not be serialized"
# What the browser makes of a response with no body: a document with an empty head and an empty body.
EMPTY_DOCUMENT = b"<html><head></head><body></body></html>"
NO_BODY_SCREENSHOT_MESSAGE = "the response had no body, so there is no page to take a screenshot of"
NO_ROOT_MESSAGE = "the page has no root element, so its DOM could not be serialized"
DOM_LIMIT_MESSAGE = "the rendered DOM is larger than the DOM limit"
SIZE_UNKNOWN_MESSAGE = "the page size could not be read"
CLIPPED_MESSAGE = "the screenshot was clipped to {width}x{height} CSS pixels by the browser's screenshot limits"
SCREENSHOT_FAILED_MESSAGE = "the screenshot could not be taken"
NO_BOX_MESSAGE = "the element has no box to capture"
BOX_FAILED_MESSAGE = "the element's box could not be read"
OUTSIDE_MESSAGE = "the {target} lies outside the page"
CUT_MESSAGE = (
    "the screenshot was cut to the part of the {target} on the page: {width}x{height} CSS pixels at ({x}, {y})"
)
GEOMETRY_FAILED_MESSAGE = "the page's size could not be read"
REFERENCE_UNSUPPORTED_MESSAGE = "a region of an earlier artifact is not supported"
# The word each screenshot target is named by in an issue.
_TARGET_WORDS = {"viewport": "viewport", "full_page": "page", "region": "region", "element": "element"}
# Navigation reads the title with this fixed function in an isolated world of the main frame, never with
# page.title(), which would transfer the whole document.title. The title is cut in the page to at most TITLE_CHARS
# code points, one more than the core's title bound of 1 024, so the core can still tell that a title was cut. A
# surrogate pair counts as one code point and is never split; a lone surrogate counts as one, and the core
# replaces it.
TITLE_CHARS = 1025
TITLE_SCRIPT = """function (limit) {
  const title = document.title;
  if (typeof title !== "string") return null;
  let end = 0;
  for (let count = 0; count < limit && end < title.length; count++) {
    const unit = title.charCodeAt(end);
    const next = end + 1 < title.length ? title.charCodeAt(end + 1) : 0;
    end += unit >= 0xd800 && unit <= 0xdbff && next >= 0xdc00 && next <= 0xdfff ? 2 : 1;
  }
  return title.slice(0, end);
}"""
# A page address longer than MAX_URL_CHARS, the project's URL bound, is never passed on: the navigation or
# observation that meets one fails with this message, which never carries the address.
ADDRESS_TOO_LONG_MESSAGE = "the page's address is too long"
_DATA = "function () { return this.data; }"
_NODES = "function () { return this.nodes; }"

Readiness = Literal["ready", "timeout", "invalid", "failed"]


def context_options(profile: BrowserProfile) -> dict[str, object]:
    """The Playwright context options for a profile: the viewport, downloads accepted and no service workers, plus
    what the profile sets. Service workers are blocked so that every request a page makes passes the write guard.
    Downloads land in the worker's own ``downloads/`` directory and are kept only through an action's
    ``ActionDownloads``."""
    options: dict[str, object] = {
        "viewport": {"width": profile.viewport[0], "height": profile.viewport[1]},
        "accept_downloads": True,
        "service_workers": "block",
    }
    screen = presented_screen(profile)
    if screen is not None:
        options["screen"] = {"width": screen[0], "height": screen[1]}
    if profile.device_scale_factor is not None:
        options["device_scale_factor"] = profile.device_scale_factor
    # A desktop identity is presented through the DevTools protocol on each page (``_present``), not here.
    if profile.user_agent is not None and not is_desktop(profile):
        options["user_agent"] = profile.user_agent
    # A persona's language and time zone are applied by the engine (``persona_arguments``), not overridden here.
    if profile.locale is not None and profile.persona is None:
        options["locale"] = profile.locale
    if profile.timezone is not None and profile.persona is None:
        options["timezone_id"] = profile.timezone
    return options


_EVERY_URL = re.compile(r".*", re.DOTALL)


# Auto-attach to shared workers only, each paused before its script runs.
SHARED_WORKER_ATTACH = {
    "autoAttach": True,
    "waitForDebuggerOnStart": True,
    "flatten": True,
    "filter": [{"type": "shared_worker", "exclude": False}, {"exclude": True}],
}


async def _block_shared_workers(browser: Any, guard: WriteGuard) -> CDPSession:
    """Close every shared worker the browser starts before any of its script runs, recording it as refused.

    A shared worker's requests do not pass the context's routes, so the write guard could not see them; service
    workers are blocked by the context options and dedicated workers' requests are routed like the page's own.
    """
    session = cast("CDPSession", await browser.new_browser_cdp_session())

    def attached(params: dict[str, Any]) -> None:
        info = params.get("targetInfo") or {}
        if info.get("type") != "shared_worker":
            return
        url = info.get("url")
        guard.refuse("SHAREDWORKER", url if isinstance(url, str) else "")
        target = info.get("targetId")
        task = asyncio.ensure_future(session.send("Target.closeTarget", {"targetId": target}))
        task.add_done_callback(_quiet)

    session.on("Target.attachedToTarget", attached)
    await session.send("Target.setAutoAttach", SHARED_WORKER_ATTACH)
    return session


def _quiet(task: asyncio.Future[Any]) -> None:
    """Consume a background CDP call's outcome; a failure leaves the worker paused, which runs nothing."""
    if not task.cancelled():
        task.exception()


def _guarded_request(guard: WriteGuard) -> Any:
    """The context route handler: a request the guard allows falls through to other routes, any other is aborted."""

    async def handle(route: Route) -> None:
        request = route.request
        try:
            resource_type, page_url, navigation = _request_facts(request)
            allowed = guard.decide(
                request.method, request.url, resource_type=resource_type, page_url=page_url, navigation=navigation
            )
        except Exception:  # noqa: BLE001 - a request the guard cannot read is refused
            allowed = False
        try:
            if allowed:
                await route.fallback()
            else:
                await route.abort("blockedbyclient")
        except Exception as error:  # noqa: BLE001 - a page or context that closed meanwhile needs no answer
            logger.debug("a guarded request could not be answered (%s)", type(error).__name__)

    return handle


def _request_facts(request: Any) -> tuple[str | None, str | None, bool]:
    """A request's resource type, its page's top-level URL and whether it is a navigation, for the write guard.

    A fact that cannot be read is None; a navigation flag that cannot be read counts as a navigation, so the
    request is never taken for a background write.
    """
    try:
        kind = request.resource_type
    except Exception:  # noqa: BLE001 - an unreadable type is no type
        kind = None
    try:
        url = request.frame.page.url
    except Exception:  # noqa: BLE001 - a request without a page (a worker's, or a closed page's) has none
        url = None
    try:
        navigation = request.is_navigation_request() is not False
    except Exception:  # noqa: BLE001 - unknown is treated as a navigation
        navigation = True
    return (kind if isinstance(kind, str) else None), (url if isinstance(url, str) else None), navigation


def _refused_socket(guard: WriteGuard) -> Any:
    """The context WebSocket handler: never connects to the server, closes the page's side and records it."""

    async def refuse(socket: WebSocketRoute) -> None:
        try:
            guard.refuse("WEBSOCKET", socket.url)
            await socket.close(code=1008, reason="refused by the browser's write guard")
        except Exception as error:  # noqa: BLE001 - a page that went away needs no close
            logger.debug("a refused WebSocket could not be closed (%s)", type(error).__name__)

    return refuse


def _failed(code: IssueCode, message: str, outcome: Outcome = "failed") -> ProviderResult[Any]:
    return ProviderResult(outcome, None, (Issue(code, message[:MAX_ISSUE_MESSAGE_CHARS] or code),))


def _lost() -> ProviderResult[Any]:
    return _failed("interrupted", "the browser session's browser was lost", "interrupted")


def _canceled(message: str) -> ProviderResult[Any]:
    return _failed("cancelled", message, "cancelled")


def _not_web() -> ProviderResult[Any]:
    return _failed("retrieval_failed", "the session's page is not a web page; navigate it to observe it")


def _too_long() -> ProviderResult[Any]:
    return _failed("retrieval_failed", ADDRESS_TOO_LONG_MESSAGE)


def _over_bound(url: str) -> bool:
    """True when ``url``, a page address Playwright reported, is longer than ``MAX_URL_CHARS``."""
    return len(url) > MAX_URL_CHARS


def _refused() -> ProviderResult[Any]:
    return _failed("access_restricted", "the destination is not permitted")


def _is_web(url: str) -> bool:
    try:
        return urlsplit(url).scheme.lower() in WEB_SCHEMES
    except ValueError:
        return False


def _web(urls: Sequence[str]) -> list[str]:
    """The http(s) URLs of ``urls``; any other scheme is no network destination and is classified separately."""
    return [url for url in urls if _is_web(url)]


async def _await_error_page(committed: asyncio.Event, end: float) -> None:
    """Wait until Chromium has committed its error page for a failed load, at most ``ERROR_PAGE_WAIT_S`` and ``end``.

    A load that fails without an error page, such as an aborted one, costs that bounded wait and nothing else.
    """
    left = min(ERROR_PAGE_WAIT_S, end - time.monotonic())
    if left <= 0:
        return
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(committed.wait(), left)


def _retrieve(task: asyncio.Task[Any]) -> None:
    """Retrieve the outcome of a call stopped by cancellation, so a late failure is logged, never unretrieved."""
    if not task.cancelled() and task.exception() is not None:
        logger.info("a canceled browser call failed (%s)", type(task.exception()).__name__)


async def _race[T](
    work: Coroutine[Any, Any, ProviderResult[T]],
    context: ProviderExecutionContext,
    canceled: str,
    crashed: asyncio.Event,
) -> ProviderResult[T]:
    """Run ``work`` until it answers, ``context.cancellation`` is requested, which answers ``cancelled``, or
    ``crashed`` is set, which answers that the browser was lost.

    A stopped ``work`` is stopped where it is; its cleanup runs as it unwinds and is waited for.
    """
    if context.cancellation.requested():
        work.close()
        return _canceled(canceled)
    if crashed.is_set():
        work.close()
        return _lost()
    working = asyncio.ensure_future(work)
    stopping = asyncio.ensure_future(context.cancellation.wait())
    crashing = asyncio.ensure_future(crashed.wait())
    try:
        await asyncio.wait((working, stopping, crashing), return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopping.cancel()
        crashing.cancel()
        if not working.done():
            working.cancel()
            working.add_done_callback(_retrieve)
    if working.cancelled() or not working.done():
        await asyncio.wait((working,))
        return _lost() if crashed.is_set() and not context.cancellation.requested() else _canceled(canceled)
    return working.result()


async def _send(cdp: CDPSession, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return cast("dict[str, Any]", await cdp.send(method, params))


async def _cleanup(cdp: CDPSession) -> None:
    """Release the observation's remote objects, the listed elements' wrappers included, and detach its CDP
    session, each step within ``CDP_CLEANUP_S``.

    It also runs while the observation unwinds from a deadline or a cancellation, so it is waited out even if
    this task is canceled meanwhile, and that cancellation is re-raised afterwards. Once canceled, the wait goes
    on in a shielded cancel scope, because an anyio cancel scope re-delivers its cancellation on every event loop
    cycle. A step that fails or takes too long is logged and the next one still runs; the browser drops a
    detached session's objects in any case.
    """

    async def steps() -> None:
        async def release() -> None:
            # Both groups in one step, so the cleanup takes two bounded steps however a blocked page answers.
            await asyncio.gather(
                cdp.send("Runtime.releaseObjectGroup", {"objectGroup": OBJECT_GROUP}),
                cdp.send("Runtime.releaseObjectGroup", {"objectGroup": ELEMENT_GROUP}),
            )

        calls = (
            ("release the observation's objects and the listed elements' wrappers", release),
            ("detach the observation's CDP session", cdp.detach),
        )
        for step, call in calls:
            try:
                await asyncio.wait_for(call(), CDP_CLEANUP_S)
            except Exception as error:  # noqa: BLE001 - cleanup goes on; a closed page took the objects with it
                logger.info("browser observation: could not %s (%s)", step, type(error).__name__)

    task = asyncio.ensure_future(steps())
    canceled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            if canceled is None:
                await asyncio.shield(task)
            else:
                with anyio.CancelScope(shield=True):
                    await asyncio.wait((task,))
        except asyncio.CancelledError as error:
            canceled = canceled or error
    if canceled is not None:
        raise canceled


async def _release_group(cdp: CDPSession, group: str) -> None:
    """Release one object group of ``cdp`` within ``CDP_CLEANUP_S``; a failure is logged, not raised."""
    try:
        await asyncio.wait_for(cdp.send("Runtime.releaseObjectGroup", {"objectGroup": group}), CDP_CLEANUP_S)
    except Exception as error:  # noqa: BLE001 - the group goes with the session when it is detached
        logger.info("browser observation: could not release an object group (%s)", type(error).__name__)


DOCUMENT_RESPONSES_KEPT = 16
"""How many of a navigation's latest main-frame document responses are kept to choose the page's own from."""


@dataclass
class _Hops:
    """The main-frame request URLs of one navigation, whether one of them was longer than ``MAX_URL_CHARS``, in
    which case it is not kept, and the latest main-frame document responses received while it loaded."""

    urls: list[str] = field(default_factory=list)
    over_bound: bool = False
    documents: deque[Any] = field(default_factory=lambda: deque(maxlen=DOCUMENT_RESPONSES_KEPT))


class _ExtractionFailed(Exception):
    """The extraction function threw, or the browser answered in a shape the observation cannot use."""


@dataclass(frozen=True)
class _Extracted:
    """The extraction's data by value, the remote object ID of each listed element's wrapper, whether the
    extraction found an open shadow root, and the CDP session that holds the wrappers."""

    data: object
    handles: list[str]
    open_shadow: bool
    shadow_unread: bool
    session: CDPSession
    # Addresses of the shown object and embed elements, whose content is not read.
    embedded: tuple[str, ...] = ()


async def _main_frame(cdp: CDPSession) -> str:
    """The ID of the page's main frame, which is the page target's ID.

    ``Target.getTargetInfo`` names it with the target's type, title and URL, which the browser caps (4 096 title
    characters; a URL over 2 MiB characters is reported as the document's earlier one), whereas
    ``Page.getFrameTree`` carries the name and URL of every frame of the page, as many and as long as the page
    makes them.
    """
    info = await _send(cdp, "Target.getTargetInfo")
    frame = info["targetInfo"]["targetId"]
    if not isinstance(frame, str):
        raise _ExtractionFailed
    return frame


async def _isolated_world(cdp: CDPSession, frame: str) -> int:
    """A new isolated world of the frame ``frame`` of ``cdp``'s page: its execution context ID. The world belongs
    to the frame's current document and ends with it."""
    world = await _send(
        cdp, "Page.createIsolatedWorld", {"frameId": frame, "worldName": OBSERVE_WORLD, "grantUniveralAccess": False}
    )
    context_id = world["executionContextId"]
    if type(context_id) is not int:
        raise _ExtractionFailed
    return context_id


async def _main_world(cdp: CDPSession) -> int:
    """A new isolated world of the page's main frame: its execution context ID."""
    return await _isolated_world(cdp, await _main_frame(cdp))


async def _frame_documents(cdp: CDPSession) -> dict[str, str]:
    """The frames of ``cdp``'s page that hold a document, by frame ID, with each document's origin.

    ``Runtime.enable`` reports every existing execution context before it answers, each with its ID, origin,
    world name and frame ID; an origin is a scheme, host and port, so the reports grow only with the number of
    contexts, and Chromium creates at most 1 000 frames for a page. ``Page.getFrameTree`` would carry the name and
    URL of every frame, as long as the page makes them. ``Runtime.enable`` also replays the console messages V8
    stored, which are discarded first: V8 keeps up to 1 000 of them, whatever the page logged.
    """
    found: dict[str, str] = {}

    def created(event: object) -> None:
        described = event.get("context") if isinstance(event, dict) else None
        if not isinstance(described, dict) or len(found) >= FRAME_DOCUMENTS_MAX:
            return
        details = described.get("auxData")
        if not isinstance(details, dict) or details.get("isDefault") is not True:
            return
        frame, origin = details.get("frameId"), described.get("origin")
        if isinstance(frame, str) and isinstance(origin, str):
            found[frame] = origin[:FRAME_SRC_CHARS]

    cdp.on("Runtime.executionContextCreated", created)
    await _send(cdp, "Runtime.discardConsoleEntries")
    try:
        await _send(cdp, "Runtime.enable")
    finally:
        await _send(cdp, "Runtime.disable")
    return found


async def _call(cdp: CDPSession, function: str, context_id: int, *arguments: object) -> object:
    """``function`` called in the execution context ``context_id`` with ``arguments``: its answer by value."""
    called = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": function,
            "executionContextId": context_id,
            "arguments": [{"value": argument} for argument in arguments],
            "returnByValue": True,
        },
    )
    if "exceptionDetails" in called:
        raise _ExtractionFailed
    return called["result"].get("value")


async def _frame_data(cdp: CDPSession, context_id: int, request_args: dict[str, int]) -> object:
    """``EXTRACTION_SCRIPT``'s data for the document of the isolated world ``context_id``; its element list is
    left in ``OBJECT_GROUP``, unread."""
    called = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": EXTRACTION_SCRIPT,
            "executionContextId": context_id,
            "arguments": [{"value": request_args}],
            "returnByValue": False,
            "objectGroup": OBJECT_GROUP,
        },
    )
    if "exceptionDetails" in called or "objectId" not in called.get("result", {}):
        raise _ExtractionFailed
    data = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": _DATA,
            "objectId": called["result"]["objectId"],
            "returnByValue": True,
            "objectGroup": OBJECT_GROUP,
        },
    )
    if "exceptionDetails" in data:
        raise _ExtractionFailed
    return data["result"].get("value")


@dataclass
class _Frames:
    """What reading a page's frames produced: each content frame with something to show, the frames' staged DOMs,
    and the origins of the content frames not read and of those whose document did not load, in document order."""

    contents: list[FrameContent] = field(default_factory=list)
    staged: list[BrowserRepresentation] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    not_loaded: list[str] = field(default_factory=list)


def _named(origins: Sequence[str]) -> str:
    """``origins`` without repeats, in order, at most ``MAX_ORIGINS_NAMED`` of them, joined for a message."""
    return ", ".join(list(dict.fromkeys(origins))[:MAX_ORIGINS_NAMED])


def _unaccounted(page: Page, documents: Mapping[str, str]) -> list[str]:
    """The origins of frames the browser lists for ``page`` beyond those whose document the page's CDP session
    reported, as one in another process would be: they cannot be read."""
    listed = Counter(origin_of(frame.url) for frame in page.frames[1:])
    if sum(listed.values()) <= len(documents):
        return []
    missing = listed - Counter(documents.values())
    return list(missing.elements()) or ["unknown"]


def _headings(parsed: Extraction) -> tuple[Heading, ...]:
    return tuple(Heading(text, Locator(type="element"), level) for level, text in parsed.headings)


def _links(parsed: Extraction) -> tuple[Link, ...]:
    return tuple(Link(href, resolved, "unknown", text) for href, resolved, text in parsed.links)


@dataclass
class _FramePlan:
    """Which frames of a page an observation reads, by frame ID with the URL and inline flag each is labeled
    with, in document order; the origins of the content frames it does not read; and those of the content frames
    whose document did not load."""

    reads: list[tuple[str, str, bool]] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    not_loaded: list[str] = field(default_factory=list)


def _shown(place: FramePlace, path: tuple[int, ...], label: str) -> list[tuple[tuple[int, ...], str, str]]:
    """The frames ``place``'s document shows, last first: each one's path, frame element address and parent label."""
    return [((*path, index), place.shown[index], label) for index in sorted(place.shown, reverse=True)]


def _plan_frames(page_url: str, top: FramePlace, children: Mapping[str, tuple[FramePlace | None, str]]) -> _FramePlan:
    """The plan for reading the content frames of a page whose main frame's place is ``top``.

    ``children`` holds every other frame by ID: its place, or None when it could not be read, and its document's
    origin. A content frame is one its parent's document shows whose parent is the top or a content frame itself.
    They are taken in document order (each frame before the frames inside it), up to ``MAX_FRAMES`` and no deeper
    than ``MAX_FRAME_DEPTH``; the rest are named. A frame that cannot be placed, as one inside a shadow tree cannot,
    is named whether or not it is shown, because whether it is cannot be told.
    """
    plan = _FramePlan()
    by_path: dict[tuple[int, ...], tuple[str, FramePlace] | None] = {}
    for frame, (place, origin) in children.items():
        if place is None or not place.path:
            plan.unread.append(origin)
        elif place.path in by_path:
            # Two frames claim one place, as frames reordered between their placements can: which one the page
            # shows there cannot be told, so every frame claiming it is named and none is read.
            earlier = by_path[place.path]
            if earlier is not None:
                plan.unread.append(children[earlier[0]][1])
            plan.unread.append(origin)
            by_path[place.path] = None
        else:
            by_path[place.path] = (frame, place)
    # Each pending entry is a shown frame: its path, its frame element's address, and its parent's label. The
    # stack is filled in reverse, so frames come out in document order, each before the frames inside it.
    pending = _shown(top, (), page_url)
    while pending:
        path, src, parent_label = pending.pop()
        named = origin_of(src) if src else origin_of(parent_label)
        if path in by_path and by_path[path] is None:
            # Its frames are named already; so are the frames inside them, whose parent cannot be told either.
            for inner, entry in by_path.items():
                if entry is not None and inner[: len(path)] == path and len(inner) > len(path):
                    plan.unread.append(children[entry[0]][1])
            continue
        entry = by_path.get(path)
        if entry is None:
            plan.unread.append(named)
            continue
        frame, place = entry
        if place.error:
            plan.not_loaded.append(named)
            continue
        own = parent_label if place.inline else place.url
        if len(path) > MAX_FRAME_DEPTH or len(plan.reads) >= MAX_FRAMES:
            plan.unread.append(origin_of(own))
        else:
            plan.reads.append((frame, own, place.inline))
        pending.extend(_shown(place, path, own))
    return plan


async def _evaluate(cdp: CDPSession, request_args: dict[str, int]) -> tuple[object, list[str]]:
    """Run ``EXTRACTION_SCRIPT`` in an isolated world of the main frame: its data by value, and the remote object
    IDs of the listed elements' wrappers, in order, held in ``ELEMENT_GROUP``.

    The wrapper list is read without previews, and each wrapper is a plain object whose element sits in a
    non-enumerable property, so every reply names a wrapper only as "Object". The wrappers themselves are never
    inspected: their own properties would describe the element, attributes included.
    """
    context_id = await _main_world(cdp)
    called = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": EXTRACTION_SCRIPT,
            "executionContextId": context_id,
            "arguments": [{"value": request_args}],
            "returnByValue": False,
            "objectGroup": OBJECT_GROUP,
        },
    )
    if "exceptionDetails" in called or "objectId" not in called.get("result", {}):
        raise _ExtractionFailed
    extracted = called["result"]["objectId"]
    data = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {"functionDeclaration": _DATA, "objectId": extracted, "returnByValue": True, "objectGroup": OBJECT_GROUP},
    )
    listed = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": _NODES,
            "objectId": extracted,
            "returnByValue": False,
            "generatePreview": False,
            "objectGroup": ELEMENT_GROUP,
        },
    )
    if "exceptionDetails" in data or "exceptionDetails" in listed or "objectId" not in listed.get("result", {}):
        raise _ExtractionFailed
    # The values Runtime.getProperties returns join the object group of the object it is asked about, so the
    # wrappers are held in ELEMENT_GROUP with their list.
    properties = await _send(
        cdp,
        "Runtime.getProperties",
        {"objectId": listed["result"]["objectId"], "ownProperties": True, "generatePreview": False},
    )
    wrappers: dict[int, str] = {}
    for entry in properties["result"]:
        name = entry.get("name")
        if not isinstance(name, str) or not name.isdigit():
            continue
        value = entry.get("value", {})
        object_id = value.get("objectId")
        if value.get("type") != "object" or not isinstance(object_id, str):
            raise _ExtractionFailed
        wrappers[int(name)] = object_id
    count = min(len(wrappers), COLLECT_LIMIT)
    if any(index not in wrappers for index in range(count)):
        raise _ExtractionFailed
    return data["result"].get("value"), [wrappers[index] for index in range(count)]


class _DomTooLarge(Exception):
    """The DOM's slices added up to more than the DOM limit."""


_DOM = ("dom",)
_SCREENSHOT = ("screenshot",)
_EXTRACTED_OUTPUTS = ("text", "headings", "links", "elements", "screenshot")
"""The requested outputs an observation loses when the page cannot be extracted, in vocabulary order (PC-058)."""
_FRAME_OUTPUTS = ("text", "headings", "links", "dom")
"""The requested outputs a page's frames are read for; elements in frames are never listed."""


@dataclass
class _Transfer:
    """Why a transfer to staging ended early, for the caller that sees only that staging failed."""

    exceeded: bool = False
    failed: bool = False
    timed_out: bool = False


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _utf8(text: str) -> bytes:
    """``text`` as UTF-8. A page can put a lone surrogate in a text node; it becomes U+FFFD, as the browser's own
    encoding does, instead of losing the DOM."""
    return _LONE_SURROGATE.sub("\ufffd", text).encode()


async def _hold_dom(cdp: CDPSession, context_id: int) -> tuple[str, int, int] | None:
    """Serialize the DOM in the isolated world ``context_id`` and hold it there: its object ID, its length in
    UTF-16 units and its UTF-8 size in bytes. None when the document has no root element."""
    held = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {
            "functionDeclaration": DOM_SERIALIZE_SCRIPT,
            "executionContextId": context_id,
            "returnByValue": False,
            "objectGroup": OBJECT_GROUP,
        },
    )
    if "exceptionDetails" in held or "objectId" not in held.get("result", {}):
        raise _ExtractionFailed
    holder = held["result"]["objectId"]
    sized = await _send(
        cdp,
        "Runtime.callFunctionOn",
        {"functionDeclaration": DOM_SIZE_SCRIPT, "objectId": holder, "returnByValue": True},
    )
    if "exceptionDetails" in sized:
        raise _ExtractionFailed
    value = sized["result"].get("value")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _ExtractionFailed
    length, size = value.get("length"), value.get("bytes")
    if type(length) is not int or type(size) is not int or length < 0 or size < 0:
        raise _ExtractionFailed
    return holder, length, size


async def _dom_chunks(
    cdp: CDPSession, holder: str, length: int, limit: int, transfer: _Transfer
) -> AsyncIterator[bytes]:
    """The held DOM as UTF-8, one slice of the browser's string at a time, never more than ``limit`` bytes in all."""
    start = 0
    total = 0
    try:
        while start < length:
            answer = await _send(
                cdp,
                "Runtime.callFunctionOn",
                {
                    "functionDeclaration": DOM_SLICE_SCRIPT,
                    "objectId": holder,
                    "arguments": [{"value": start}, {"value": start + DOM_SLICE_UNITS}],
                    "returnByValue": True,
                },
            )
            value = answer["result"].get("value") if "exceptionDetails" not in answer else None
            text = value.get("text") if isinstance(value, dict) else None
            following = value.get("next") if isinstance(value, dict) else None
            if not isinstance(text, str) or type(following) is not int or not start < following <= length:
                raise _ExtractionFailed
            data = _utf8(text)
            total += len(data)
            if total > limit:
                raise _DomTooLarge
            start = following
            yield data
    except _DomTooLarge:
        transfer.exceeded = True
        raise
    except Exception:
        transfer.failed = True
        raise


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    """``data`` in chunks of ``STAGE_CHUNK_BYTES``."""
    for start in range(0, len(data), STAGE_CHUNK_BYTES):
        yield data[start : start + STAGE_CHUNK_BYTES]


def utf16_length(value: str) -> int:
    """The length of ``value`` as the page counts it, in UTF-16 code units."""
    return len(value.encode("utf-16-le")) // 2


def _milliseconds(seconds: float) -> float:
    """A Playwright timeout for ``seconds``; never 0, which Playwright reads as no timeout at all."""
    return max(1.0, seconds * 1000)


def _now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _without_fragment(url: str) -> str:
    return url.split("#", 1)[0]


def _same_origin(first: str, second: str) -> bool:
    try:
        return parse_origin(first) == parse_origin(second)
    except Exception:  # noqa: BLE001 - an address that is not an absolute http(s) URL has no origin to share
        return False


def _page_document(responses: Sequence[Any], page_url: str) -> Any:
    """The document response the page shows at ``page_url``, or None when none can be told.

    ``responses`` are the navigation's main-frame document responses in the order received. A script on the page
    can navigate again before the page is read, so the response ``goto`` answered with need not be the page's own.
    The page's own is the latest response for its URL; when none matches it, for instance after the page changed
    its address with the history API, the latest response from the page's origin stands in for it. A response
    from another origin is never the page's, so a page cannot pass one origin's status or headers off as
    another's.
    """

    def same_address(url: str) -> bool:
        return _without_fragment(url) == _without_fragment(page_url)

    def same_origin(url: str) -> bool:
        return _same_origin(url, page_url)

    wanted: Callable[[str], bool]
    for wanted in (same_address, same_origin):
        for response in reversed(responses):
            try:
                url = response.url
            except Exception:  # noqa: BLE001, S112 - a response whose address cannot be read is no candidate
                continue
            if isinstance(url, str) and wanted(url):
                return response
    return None


def _error_without_body(hops: _Hops, requested: str) -> Any:
    """The error response a failed navigation ended in, or None when it ended in none.

    That is the latest main-frame document response, when it answers the navigation's last request with a status of
    400 to 599 and is not too long to report. A browser with error pages of its own fails the load of such a
    response when it has no body, where it would have shown a body.
    """
    if not hops.documents:
        return None
    document = hops.documents[-1]
    last = hops.urls[-1] if hops.urls else requested
    try:
        url, status = document.url, document.status
    except Exception:  # noqa: BLE001 - a response that cannot be read is not reported
        return None
    if not isinstance(url, str) or _over_bound(url) or not _is_web(url):
        return None
    if _without_fragment(url) != _without_fragment(last):
        return None
    if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status <= 599:
        return None
    return document


def _status_facts(response: Any) -> tuple[int | None, int | None]:
    """The final HTTP status and Retry-After, in milliseconds, of a navigation's document response.

    Either is None when there was no response, or when the controller could not read a valid value: a status
    outside 100-599, or a Retry-After that is absent, past, unparseable or negative.
    """
    if response is None:
        return None, None
    status = response.status
    if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
        return None, None
    try:
        headers = response.headers
    except Exception:  # noqa: BLE001 - headers that cannot be read leave the Retry-After unknown
        return status, None
    if not isinstance(headers, dict):
        return status, None
    return status, parse_retry_after_ms(headers, now=datetime.now(UTC))


async def _document_headers(response: Any, wait_s: float) -> tuple[tuple[tuple[str, str], ...], bool, bool]:
    """The challenge signal headers of a navigation's document response, and whether it carried ``no-store``.

    ``headers_array()`` lists every header line, where ``headers`` joins repeated lines into one value, so a marker in
    any line is seen, and every ``Cache-Control`` line is read for ``no-store``, and with ``Set-Cookie`` for whether
    the response is private to its visitor. It may wait for the raw headers, so the wait is bounded by ``wait_s``.
    The result is (signal headers, no-store, private). When there was no response or the headers cannot be read in
    time, it is no headers and no ``no-store``, and private, since whether the page differs per visitor cannot be told.
    """
    if response is None:
        return (), False, True
    try:
        entries = await asyncio.wait_for(response.headers_array(), timeout=max(0.0, wait_s))
        pairs = [(entry["name"], entry["value"]) for entry in entries]
        pairs = [pair for pair in pairs if isinstance(pair[0], str) and isinstance(pair[1], str)]
    except Exception:  # noqa: BLE001 - headers that cannot be read report no signal headers, no no-store, and private
        return (), False, True
    no_store = any(name.lower() == "cache-control" and is_no_store(value) for name, value in pairs)
    return signal_header_values(pairs), no_store, is_private_response(pairs)


async def _close_quietly(page: Page) -> None:
    try:
        await page.close()
    except Exception as error:  # noqa: BLE001 - a popup that cannot be closed goes with its context
        logger.warning("a popup could not be closed (%s)", type(error).__name__)


async def _serve_identity_page(route: Route) -> None:
    await route.fulfill(status=200, content_type="text/html", body=_IDENTITY_PAGE)


async def native_identity(browser: Browser) -> dict[str, Any]:
    """What the engine reports of itself in a context of its own with no override, which is then closed."""
    context = await browser.new_context(service_workers="block")
    try:
        page = await context.new_page()
        await page.route(IDENTITY_URL, _serve_identity_page)
        await page.goto(IDENTITY_URL)
        return cast("dict[str, Any]", await page.evaluate(_NATIVE_IDENTITY_SCRIPT))
    finally:
        await context.close()


async def _present(cdp: CDPSession, override: dict[str, Any]) -> None:
    """Make ``cdp``'s page, its frames and the dedicated workers they start present ``override``.

    The override lasts as long as ``cdp`` stays attached. Cross-site frames follow it, and so do workers, as long
    as the context itself sets no user agent: a second override on the page would give its workers no brands.
    """
    await cdp.send("Emulation.setUserAgentOverride", override)


@dataclass(frozen=True)
class _Target:
    """An action's element: its wrapper, the CDP session holding it and the facts it was observed with."""

    wrapper: str
    cdp: CDPSession
    facts: ElementFacts


@dataclass(frozen=True)
class _Probe:
    cdp: CDPSession
    object_id: str


_CALL_FAILED = object()


def _allowance_problem(action: object, allowed: Allowed, secret: str | None) -> str | None:
    """Why the core's authorized effect does not fit ``action``, or None when it does."""
    if isinstance(action, FillLogin):
        if allowed.effect_class != "authenticate" or allowed.login_origin is None:
            return "fill_login needs an authorized login"
        if not secret:
            return "fill_login needs the login's value"
        return None
    if secret is not None:
        return "only fill_login types a login's value"
    if isinstance(action, (Fill, Select, Scroll)) and allowed.effect_class != "read":
        return "the action's authorized effect does not fit it"
    return None


async def _element_call(cdp: CDPSession, wrapper: str, op: str, arg: object, end: float) -> object:
    """``ELEMENT_SCRIPT``'s answer to ``op`` for the element of ``wrapper``, or ``_CALL_FAILED``."""
    try:
        async with asyncio.timeout(max(0.0, end - time.monotonic())):
            reply = await _send(
                cdp,
                "Runtime.callFunctionOn",
                {
                    "functionDeclaration": ELEMENT_SCRIPT,
                    "objectId": wrapper,
                    "arguments": [{"value": op}, {"value": arg}],
                    "returnByValue": True,
                },
            )
    except Exception as error:  # noqa: BLE001 - a wrapper whose world is gone reaches no element
        logger.info("a browser element could not be reached (%s)", type(error).__name__)
        return _CALL_FAILED
    if "exceptionDetails" in reply:
        return _CALL_FAILED
    return reply.get("result", {}).get("value")


def element_rect(reply: object) -> Rect | ProviderResult[Any]:
    """The element's box from ``ELEMENT_SCRIPT``'s ``box`` reply, or the failure that explains why there is none.

    A null reply is an element no longer in the document, ``stale_handle``; a box without an area is
    ``invalid_request``; a failed call or a malformed reply is ``extraction_failed``.
    """
    if reply is None:
        return _failed("stale_handle", STALE_ELEMENT_MESSAGE)
    box = parse_box(reply)
    if box is not None:
        return box
    if isinstance(reply, list) and len(reply) == 4 and all(type(item) in (int, float) for item in reply):
        return _failed("invalid_request", NO_BOX_MESSAGE)
    return _failed("extraction_failed", BOX_FAILED_MESSAGE)


async def _read_probe(probe: _Probe, end: float) -> tuple[int, int] | None:
    """The mutations and scroll events ``probe`` counted, or None when it cannot be read."""
    try:
        async with asyncio.timeout(max(0.0, end - time.monotonic())):
            reply = await _send(
                probe.cdp,
                "Runtime.callFunctionOn",
                {"functionDeclaration": PROBE_READ_SCRIPT, "objectId": probe.object_id, "returnByValue": True},
            )
    except Exception as error:  # noqa: BLE001 - a replaced document's probe is gone
        logger.info("a browser action's probe could not be read (%s)", type(error).__name__)
        return None
    value = reply.get("result", {}).get("value")
    if "exceptionDetails" in reply or not isinstance(value, list) or len(value) != 2:
        return None
    mutations, scrolls = value
    if type(mutations) is not int or type(scrolls) is not int:
        return None
    return mutations, scrolls


async def _perform(
    cdp: CDPSession, page: Page, action: object, target: _Target | None, secret: str | None, end: float
) -> str | None:
    """Send ``action``'s trusted input; a message when it could not be sent and nothing was done."""
    if isinstance(action, Scroll):
        size = page.viewport_size or {"width": 800, "height": 600}
        dx, dy = _WHEEL[action.direction]
        await _send(
            cdp,
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": size["width"] / 2,
                "y": size["height"] / 2,
                "deltaX": dx * action.pixels,
                "deltaY": dy * action.pixels,
            },
        )
        return None
    if isinstance(action, Press):
        if target is not None and await _element_call(target.cdp, target.wrapper, "focus", False, end) is not True:
            return UNFOCUSED_MESSAGE
        await _press(cdp, action.key)
        return None
    if target is None:
        return STALE_ELEMENT_MESSAGE
    if isinstance(action, Click):
        point = await _element_call(cdp, target.wrapper, "point", None, end)
        if not (isinstance(point, list) and len(point) == 2 and all(isinstance(v, (int, float)) for v in point)):
            return COVERED_MESSAGE
        x, y = point
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            event: dict[str, Any] = {"type": kind, "x": x, "y": y}
            if kind != "mouseMoved":
                event.update(button="left", clickCount=1)
            await _send(cdp, "Input.dispatchMouseEvent", event)
        return None
    if isinstance(action, Select):
        chosen = await _element_call(cdp, target.wrapper, "select", action.value, end)
        return None if chosen is True else UNCHOSEN_MESSAGE
    if isinstance(action, Fill) and target.facts.input_type in _SET_INPUT_TYPES:
        done = await _element_call(cdp, target.wrapper, "set", action.value, end)
        return None if done is True else UNFOCUSED_MESSAGE
    if isinstance(action, (Fill, FillLogin)):
        if await _element_call(cdp, target.wrapper, "focus", True, end) is not True:
            return UNFOCUSED_MESSAGE
        text = action.value if isinstance(action, Fill) else secret or ""
        # The page's own handlers may have moved focus since; the text goes only where it was meant to.
        if await _element_call(cdp, target.wrapper, "focused", target.facts.frame_origin, end) is not True:
            return UNFOCUSED_MESSAGE
        await _send(cdp, "Input.insertText", {"text": text})
        return None
    return "the action is not supported"


async def _press(cdp: CDPSession, name: str) -> None:
    key, code, virtual, text = KEYS[name]
    down: dict[str, Any] = {
        "type": "keyDown" if text else "rawKeyDown",
        "key": key,
        "code": code,
        "windowsVirtualKeyCode": virtual,
        "nativeVirtualKeyCode": virtual,
    }
    if text:
        down.update(text=text, unmodifiedText=text)
    await _send(cdp, "Input.dispatchKeyEvent", down)
    await _send(
        cdp,
        "Input.dispatchKeyEvent",
        {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": virtual, "nativeVirtualKeyCode": virtual},
    )


class _Watch:
    """What the main frame does after an action: whether a navigation started, failed or committed."""

    def __init__(self, page: Page, on_commit: Callable[[], None] | None = None) -> None:
        self.started = asyncio.Event()
        self.failed = asyncio.Event()
        self.committed = asyncio.Event()
        self.timed_out = False
        self._page = page
        self._requests: set[object] = set()
        main = page.main_frame

        def on_request(request: Request) -> None:
            try:
                if request.is_navigation_request() and request.frame == main:
                    self._requests.add(request)
                    self.started.set()
            except Exception:  # noqa: BLE001, S110 - a request without a frame (a worker's) is no navigation
                pass

        def on_failed(request: Request) -> None:
            if request in self._requests:
                self.failed.set()

        def on_navigated(frame: Frame) -> None:
            if frame == main:
                self.committed.set()
                # The page that loads now is not the one the action was allowed on.
                if on_commit is not None:
                    on_commit()

        self._on_request, self._on_failed, self._on_navigated = on_request, on_failed, on_navigated
        page.on("request", on_request)
        page.on("requestfailed", on_failed)
        page.on("framenavigated", on_navigated)

    async def settle(self, page: Page, end: float) -> None:
        """Wait for the page to start a navigation within ``SETTLE_S``, then for the navigation, until ``end``."""
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        quiet = min(end, time.monotonic() + SETTLE_S)
        await _first(quiet, self.started, self.committed)
        if self.started.is_set() and not self.committed.is_set():
            await _first(end, self.committed, self.failed)
            if self.failed.is_set() and not self.committed.is_set():
                # Chromium commits its own error page to the main frame after a failed navigation.
                await _first(min(end, time.monotonic() + SETTLE_S), self.committed)
        if self.committed.is_set():
            try:
                await page.wait_for_load_state("load", timeout=_milliseconds(end - time.monotonic()))
            except PlaywrightTimeoutError:
                self.timed_out = True
            except Exception as error:  # noqa: BLE001 - the page's load state could not be read
                logger.info("a browser action's navigation could not be followed (%s)", type(error).__name__)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._page.remove_listener("request", self._on_request)
            self._page.remove_listener("requestfailed", self._on_failed)
            self._page.remove_listener("framenavigated", self._on_navigated)


async def _first(until: float, *events: asyncio.Event) -> None:
    """Wait until one of ``events`` is set or ``until`` passes."""
    waits = [asyncio.ensure_future(event.wait()) for event in events]
    try:
        await asyncio.wait(waits, timeout=max(0.0, until - time.monotonic()), return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


def _navigation_downloads(page: BrowserPage, kept: tuple[BrowserDownload, ...], popup: bool) -> BrowserPage:
    """A navigation's page with the downloads it kept; a popup it opened leaves the navigation incomplete."""
    return replace(page, downloads=kept, complete=page.complete and not popup)


def _interaction_downloads(
    result: InteractionResult, kept: tuple[BrowserDownload, ...], popup: bool
) -> InteractionResult:
    """An action's result with the downloads it kept on its page."""
    return replace(result, page=replace(result.page, downloads=kept))


class PlaywrightController:
    """Holds one Playwright context per attached engine handle."""

    def __init__(
        self,
        engine: ControllerEngine,
        *,
        policy: NetworkPolicy,
        navigation_timeout_s: float,
        screenshot_max: tuple[int, int],
        max_screenshot_pixels: int,
        max_downloads_per_action: int = DEFAULT_MAX_DOWNLOADS_PER_ACTION,
        max_action_bytes: int = DEFAULT_MAX_ACTION_BYTES,
        close_seconds: float | None = None,
        background_write_hosts: frozenset[str] = frozenset(),
    ) -> None:
        """``max_action_bytes`` is the page traffic one action may make through the worker's egress proxy; each
        action's allowance is that plus the call's download limit. ``background_write_hosts`` are the hosts the
        operator listed whose refused requests are background writes (TC-059)."""
        self._engine = engine
        self._policy = policy
        self._navigation_timeout_s = navigation_timeout_s
        self._screenshot_max = screenshot_max
        self._max_screenshot_pixels = max_screenshot_pixels
        self._max_downloads_per_action = max_downloads_per_action
        self._max_action_bytes = max_action_bytes
        self._background_write_hosts = background_write_hosts
        # Per engine handle: the profile's device scale factor, which converts the screenshot limits.
        self._scales: dict[str, float] = {}
        # The DevTools override of each handle whose profile presents a desktop identity.
        self._identities: dict[str, dict[str, Any]] = {}
        self._presenting: dict[Page, asyncio.Future[None]] = {}
        self._close_seconds = close_seconds
        self._contexts: dict[str, BrowserContext] = {}
        self._attaching: set[str] = set()
        # Per engine handle: the write guard every request of the handle's context passes (TC-059).
        self._guards: dict[str, WriteGuard] = {}
        self._pages: dict[str, Page] = {}
        self._popups: set[str] = set()
        # Set when the handle's page reports that its renderer crashed.
        self._crashes: dict[str, asyncio.Event] = {}
        self._closing: dict[str, set[asyncio.Task[None]]] = {}
        self._page_states = itertools.count(1)
        # Per engine handle: element handle ID -> the remote object ID of the element's wrapper, for the handle's
        # current page state only, and the CDP session whose ELEMENT_GROUP holds those wrappers.
        self._elements: dict[str, dict[str, str]] = {}
        self._element_sessions: dict[str, CDPSession] = {}
        # Per engine handle: the facts of the current page state's listed elements, by element handle ID, as they
        # were observed; an action re-reads them and refuses a changed element as stale.
        self._element_facts: dict[str, dict[str, ElementFacts]] = {}
        # Per engine handle: its current page state.
        self._states: dict[str, str] = {}
        # Engine handles whose page holds a login typed by fill_login, until its main frame loads a new document.
        self._typed_logins: set[str] = set()
        # Each handle's browser-level CDP session that closes shared workers.
        self._worker_watchers: dict[str, CDPSession] = {}
        # Releases of CDP sessions in the background: those of replaced page states, and those the browser created
        # after their observation stopped waiting for them.
        self._releases: set[asyncio.Task[None]] = set()
        # Per engine handle: the downloads its actions own, the requests a download is traced back through, and
        # the popups an action opened, kept open until the action's downloads are settled.
        self._downloads: dict[str, ActionDownloads] = {}
        self._requests: dict[str, RequestLog] = {}
        self._held_popups: dict[str, list[Page]] = {}
        # Per engine handle, for the running action: how its closed popups are reported, "popup" or "download".
        self._popup_kinds: dict[str, set[str]] = {}
        # Per engine handle whose navigation ended in an error response without a body: that response's URL. The
        # browser shows an error page of its own there, which is not the site's and is never read.
        self._bodiless: dict[str, str] = {}

    @property
    def close_seconds(self) -> float:
        """How long ``detach`` waits for a context to close; by default the worker's own close bound."""
        if self._close_seconds is None:
            from grenslan.browser.worker import CLOSE_SECONDS

            return CLOSE_SECONDS
        return self._close_seconds

    @close_seconds.setter
    def close_seconds(self, seconds: float) -> None:
        self._close_seconds = seconds

    async def attach(
        self, engine: EngineHandle, request: BrowserSessionRequest, context: ProviderExecutionContext | None
    ) -> ProviderResult[BrowserSession]:
        """Create the handle's one context. ``context`` is not used, so a lifecycle call passes ``None``."""
        handle = engine.handle
        if handle in self._contexts or handle in self._attaching:
            return _failed("conflict", "the engine handle already has a browser context")
        try:
            browser = self._engine.browser(handle)
            directory = self._engine.downloads_directory(handle)
        except KeyError:
            return _failed("not_found", "the engine handle is not a running browser")
        self._attaching.add(handle)
        override: dict[str, Any] | None = None
        try:
            if is_desktop(request.profile):
                # A browser started with a user agent of its own no longer tells its client hints; the service
                # then supplies what the browser reported when started without one.
                known = getattr(self._engine, "native_identity", None)
                native = known if known is not None else await native_identity(browser)
                override = desktop_override(request.profile, browser.version, native)
            options = context_options(request.profile)
            created = await browser.new_context(**cast("dict[str, Any]", options))
        except Exception as error:  # noqa: BLE001 - a failing context creation is reported, never raised
            self._attaching.discard(handle)
            lines = str(error).splitlines()
            return _failed("provider_unavailable", lines[0] if lines else type(error).__name__)
        # Intercepting every request also turns off the context's HTTP cache (Chromium serves nothing from it while
        # requests are intercepted), so no session keeps cached responses.
        guard = WriteGuard(self._background_write_hosts)
        try:
            await created.route(_EVERY_URL, _guarded_request(guard))
            await created.route_web_socket(_EVERY_URL, _refused_socket(guard))
            watcher = await _block_shared_workers(browser, guard)
        except Exception as error:  # noqa: BLE001 - a context that cannot be guarded is never used
            logger.warning("the write guard could not be installed (%s); the context is closed", type(error).__name__)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(created.close(), self.close_seconds)
            return _failed("provider_unavailable", "the browser context could not be guarded")
        finally:
            self._attaching.discard(handle)
        requests = RequestLog()
        self._downloads[handle] = ActionDownloads(
            max_files=self._max_downloads_per_action,
            watch_directory=directory,
            egress_spent=lambda: self._egress_spent(handle),
        )
        self._requests[handle] = requests
        # The context announces the downloads of every page it holds, popups included.
        created.on("request", requests.on_request)
        created.on("response", requests.on_response)
        created.on("download", lambda download: self._on_download(handle, download))
        self._contexts[handle] = created
        if override is not None:
            self._identities[handle] = override
            created.on("page", lambda opened: self._present_when_opened(handle, opened))
        self._guards[handle] = guard
        self._worker_watchers[handle] = watcher
        self._scales[handle] = request.profile.device_scale_factor or 1.0
        return ProviderResult("completed", BrowserSession(handle, "open", request.profile.profile_id))

    def refusals(self, handle: str) -> tuple[tuple[Refusal, ...], int]:
        """The requests the handle's write guard refused since the last call, and how many more it did not keep."""
        guard = self._guards.get(handle)
        return ((), 0) if guard is None else guard.drain()

    def context(self, handle: str) -> BrowserContext:
        """The context of an attached handle; ``KeyError`` for an unknown or detached one."""
        return self._contexts[handle]

    async def identity(self, handle: str) -> ObservedIdentity:
        """What a fresh secure page of the handle's context reports about the browser, unmodified."""
        page = await self.context(handle).new_page()
        sent: dict[str, str] = {}

        async def serve(route: Route) -> None:
            sent.update(await route.request.all_headers())
            await _serve_identity_page(route)

        try:
            await self.present_identity(handle, page)
            await page.route(IDENTITY_URL, serve)
            await page.goto(IDENTITY_URL)
            observed = await page.evaluate(_IDENTITY_SCRIPT)
        finally:
            await page.close()
        worker = observed.pop("worker")
        webdriver = observed.pop("webdriver", None)
        processors = observed.get("processors")
        data = observed["data"]
        brands = () if data is None else tuple((entry["brand"], entry["version"]) for entry in data["brands"])
        return ObservedIdentity(
            observed["ua"],
            brands,
            "" if data is None else data["platform"],
            False if data is None else bool(data["mobile"]),
            navigator_platform=str(observed["navigator_platform"]),
            languages=tuple(str(language) for language in observed["languages"]),
            time_zone=str(observed["time_zone"]),
            worker_agrees=None if worker is None else worker == observed,
            webdriver=webdriver if isinstance(webdriver, bool) else None,
            sent_user_agent=sent.get("user-agent"),
            sent_brands=sent.get("sec-ch-ua"),
            processors=processors if isinstance(processors, int) else None,
        )

    async def present_identity(self, handle: str, page: Page) -> None:
        """Give ``page`` the handle's desktop identity, if its profile has one; awaited before the page loads.

        The page keeps the CDP session that carries the override for as long as it lives. Every page of the
        handle's context is given the identity when it opens; this call waits until ``page`` has it. A page that
        cannot be given the identity is not to be used: the error is raised.
        """
        override = self._identities.get(handle)
        if override is None:
            return
        pending = self._presenting.get(page)
        if pending is None:

            async def present() -> None:
                async with asyncio.timeout(IDENTITY_APPLY_S):
                    await _present(await page.context.new_cdp_session(page), override)

            pending = self._presenting[page] = asyncio.ensure_future(present())
            pending.add_done_callback(_quiet)
            page.once("close", lambda _closed: self._presenting.pop(page, None))
        try:
            await asyncio.shield(pending)
        except BaseException:
            if pending.done():
                self._presenting.pop(page, None)
            raise

    def _present_when_opened(self, handle: str, page: Page) -> None:
        """Start giving a page the context opened, a popup included, the handle's identity."""

        async def present() -> None:
            try:
                await self.present_identity(handle, page)
            except Exception as error:  # noqa: BLE001 - a page closed at once cannot be given an identity
                logger.debug("a page was not given the session's identity (%s)", type(error).__name__)

        asyncio.ensure_future(present()).add_done_callback(_quiet)

    async def detach(self, session: Identifier, context: ProviderExecutionContext | None) -> ProviderResult[None]:
        """Close the handle's context. An unknown or already detached handle completes as well.

        A wedged browser can leave the close hanging, so it is given ``close_seconds``; past that the
        context is dropped anyway, and terminating the handle's worker ends the browser that holds it.
        ``context`` is not used, so a lifecycle call or a background cleanup passes ``None``.
        """
        created = self._contexts.pop(session, None)
        self._pages.pop(session, None)
        self._popups.discard(session)
        self._closing.pop(session, None)
        self._scales.pop(session, None)
        self._identities.pop(session, None)
        self._crashes.pop(session, None)
        self._guards.pop(session, None)
        self._states.pop(session, None)
        watcher = self._worker_watchers.pop(session, None)
        if watcher is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(watcher.detach(), self.close_seconds)
        self._typed_logins.discard(session)
        self._drop_elements(session)
        self._requests.pop(session, None)
        self._held_popups.pop(session, None)
        self._popup_kinds.pop(session, None)
        self._bodiless.pop(session, None)
        downloads = self._downloads.pop(session, None)
        if downloads is not None:
            downloads.discard()
        if created is not None:
            try:
                await asyncio.wait_for(created.close(), self.close_seconds)
            except TimeoutError:
                logger.warning("a browser context did not close within %.1f s; it was dropped", self.close_seconds)
        if downloads is not None:
            # Canceling and deleting the handle's downloads ran in the background; they end with the context.
            try:
                await asyncio.wait_for(downloads.settle(), self.close_seconds)
            except TimeoutError:
                logger.warning("a browser session's downloads were not released within %.1f s", self.close_seconds)
        return ProviderResult("completed", None)

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        """Load ``request.url`` in the handle's page and wait for the requested readiness until the deadline.

        The navigation races ``context.cancellation``: once it is requested, the navigation is stopped where it
        is, its listeners removed, and the answer is ``cancelled``. The files it downloads are listed in the page's
        ``downloads``; a target served as a download answers with the session's unchanged page, or ``about:blank``
        under an empty page state when the session had no page yet.
        """
        crashed = self._crash_event(request.session)
        return await _race(self._navigate(request, context), context, "the navigation was canceled", crashed)

    async def _navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        handle = request.session
        # Whatever this navigation ends with, the page may show another document, so the element handles of
        # the previous page state cannot be taken to name its nodes.
        self._drop_elements(handle)
        self._bodiless.pop(handle, None)
        created = self._contexts.get(handle)
        if created is None:
            return _lost()
        started = time.monotonic()
        end = started + remaining(context.deadline_monotonic, self._navigation_timeout_s, started)
        try:
            page = await asyncio.wait_for(self._page(handle, created), max(0.0, end - time.monotonic()))
        except TimeoutError:
            return _failed("timeout", "the page could not be opened before the deadline", "timed_out")
        except Exception as error:  # noqa: BLE001 - reported without its text
            if self._is_lost(handle, None):
                return _lost()
            logger.warning("a browser page could not be opened (%s)", type(error).__name__)
            return _failed("provider_unavailable", "the browser session could not open a page")
        if self._is_lost(handle, page):
            return _lost()
        hops = _Hops()

        def record(sent: Request) -> None:
            try:
                if sent.frame == page.main_frame and sent.is_navigation_request():
                    url = sent.url
                    if _over_bound(url):
                        hops.over_bound = True
                    else:
                        hops.urls.append(url)
            except Exception:  # noqa: BLE001, S110 - a request without a frame (a service worker's) is no hop
                pass

        error_page = asyncio.Event()

        def committed(frame: Frame) -> None:
            try:
                url = frame.url
                if frame == page.main_frame and not _over_bound(url) and url.startswith(ERROR_PAGE_PREFIX):
                    error_page.set()
            except Exception:  # noqa: BLE001, S110 - a frame that cannot be read is no error page
                pass

        def responded(received: Response) -> None:
            try:
                if received.frame == page.main_frame and received.request.is_navigation_request():
                    hops.documents.append(received)
            except Exception:  # noqa: BLE001, S110 - a response without a frame is no document of the page
                pass

        page.on("request", record)
        page.on("response", responded)
        page.on("framenavigated", committed)
        try:
            return await self._with_downloads(
                handle, context, self._load(handle, page, request, hops, end, error_page), _navigation_downloads
            )
        finally:
            page.remove_listener("request", record)
            page.remove_listener("response", responded)
            page.remove_listener("framenavigated", committed)

    async def _page(self, handle: str, created: BrowserContext) -> Page:
        """The handle's one page, created on first use; every other page the context opens is closed."""
        page = self._pages.get(handle)
        if page is not None:
            return page
        if handle not in self._closing:
            self._closing[handle] = set()

            def on_page(opened: Page) -> None:
                # The session's own page is announced before new_page returns, while no page is recorded yet.
                if self._pages.get(handle) in (None, opened):
                    return
                downloads = self._downloads.get(handle)
                if downloads is not None and downloads.is_open:
                    # Opened by the running action: it may be a download, which is captured before it is closed.
                    self._held_popups.setdefault(handle, []).append(opened)
                    return
                self._popups.add(handle)
                self._close_popup(handle, opened)

            created.on("page", on_page)
        # A creation cut off by an earlier deadline may still have opened the page; it is adopted, not duplicated.
        opened = [candidate for candidate in created.pages if not candidate.is_closed()]
        page = opened[0] if opened else await created.new_page()
        await self.present_identity(handle, page)
        crashed = self._crash_event(handle)
        page.on("crash", lambda _crashed: crashed.set())
        self._pages[handle] = page
        return page

    def _close_popup(self, handle: str, opened: Page) -> None:
        closing = self._closing.setdefault(handle, set())
        task = asyncio.ensure_future(_close_quietly(opened))
        closing.add(task)
        task.add_done_callback(closing.discard)

    def _crash_event(self, handle: str) -> asyncio.Event:
        """The event set when the handle's page reports that its renderer crashed.

        Only an attached handle's event is recorded. A detached or unknown handle gets a new event that is never
        recorded or set, so a call on it leaves nothing behind; that call answers that the browser was lost anyway.
        """
        if handle not in self._contexts:
            return asyncio.Event()
        return self._crashes.setdefault(handle, asyncio.Event())

    def _is_lost(self, handle: str, page: Page | None) -> bool:
        """True when the handle was detached, its page closed or crashed, or its browser disconnected."""
        created = self._contexts.get(handle)
        if created is None or (page is not None and page.is_closed()):
            return True
        crashed = self._crashes.get(handle)
        if crashed is not None and crashed.is_set():
            return True
        try:
            browser = created.browser
            return browser is None or not browser.is_connected()
        except Exception:  # noqa: BLE001 - a browser that cannot be asked is gone
            return True

    async def _load(
        self, handle: str, page: Page, request: Navigation, hops: _Hops, end: float, error_page: asyncio.Event
    ) -> ProviderResult[BrowserPage]:
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        if end <= time.monotonic():
            return _failed("timeout", "no response was committed before the navigation deadline", "timed_out")
        try:
            response = await page.goto(request.url, wait_until="commit", timeout=_milliseconds(end - time.monotonic()))
        except PlaywrightTimeoutError:
            return _failed("timeout", "no response was committed before the navigation deadline", "timed_out")
        except Exception as error:  # noqa: BLE001 - classified from the policy, never from the error text
            if self._is_lost(handle, page):
                return _lost()
            await _await_error_page(error_page, end)
            if hops.over_bound:
                return _too_long()
            if refused_hop(self._policy, _web([request.url, *hops.urls])):
                return _refused()
            downloads = self._downloads.get(handle)
            if downloads is not None and downloads.matches({request.url, *hops.urls}):
                # The target was served as a download: the session's document is unchanged.
                return await self._downloaded(handle, page, end)
            document = _error_without_body(hops, request.url)
            if document is not None and error_page.is_set():
                return await self._answered_without_body(handle, document, end)
            logger.info("a browser navigation failed (%s)", type(error).__name__)
            return _failed("network_error", "the page could not be loaded")
        committed_url = page.url
        if hops.over_bound or _over_bound(committed_url):
            return _too_long()
        if refused_hop(self._policy, _web([request.url, *hops.urls, committed_url])):
            return _refused()

        now = time.monotonic()
        ready_by = end - min(TITLE_RESERVE_S, (end - now) * TITLE_RESERVE_SHARE)
        readiness = await self._ready(page, request, ready_by)
        if readiness == "invalid":
            return _failed("invalid_request", "the selector is not valid CSS")
        if self._is_lost(handle, page):
            return _lost()
        url = page.url
        if hops.over_bound or _over_bound(url):
            return _too_long()
        if refused_hop(self._policy, _web([request.url, *hops.urls, url])):
            return _refused()
        if not _is_web(url):
            return _failed("retrieval_failed", "the page's final address is not an http(s) URL")

        issues: list[Issue] = []
        if readiness == "timeout":
            issues.append(Issue("timeout", "the page did not become ready before the deadline"))
        elif readiness == "failed":
            issues.append(Issue("extraction_failed", "the page's readiness could not be checked"))
        # The status, Retry-After and signal headers of the page's own document response are reported as facts; the
        # core maps them to an issue (PC-067). ``headers`` is read from the response already received. The header
        # lines are read while the title is, both within the reserve kept back from the readiness wait, so a page
        # that never became ready still reports its signal headers and the two reads together take no longer than
        # the longer one.
        document = _page_document([response, *hops.documents], url)
        http_status, retry_after_ms = _status_facts(document)
        title, (signal_headers, no_store, private_response) = await asyncio.gather(
            self._title(page, end),
            _document_headers(document, min(SIGNAL_HEADERS_WAIT_S, end - time.monotonic())),
        )
        await self._settle_popups(handle, end)
        popup = handle in self._popups
        if popup:
            self._popups.discard(handle)
            issues.append(Issue("unsupported_capability", POPUP_MESSAGE))
        complete = readiness == "ready" and not popup
        self._typed_logins.discard(handle)
        state = BrowserPage(
            session=handle,
            page_state=self._next_page_state(handle),
            url=url,
            observed_at=_now_utc(),
            complete=complete,
            title=title,
            http_status=http_status,
            retry_after_ms=retry_after_ms,
            signal_headers=signal_headers,
            no_store=no_store,
            private_response=private_response,
        )
        return ProviderResult("partial" if issues else "completed", state, tuple(issues))

    async def _answered_without_body(self, handle: str, document: Any, end: float) -> ProviderResult[BrowserPage]:
        """The answer to a navigation that ended in an error response without a body: that response's facts.

        The browser shows an error page of its own in place of such a response and reports the load as failed. The
        answer is the response's address, status and headers under a new page state, with no title; the session's
        page is remembered as that response, so that an observation answers with an empty document and never with
        the browser's error page.
        """
        url = document.url
        http_status, retry_after_ms = _status_facts(document)
        signal_headers, no_store, private_response = await _document_headers(
            document, min(SIGNAL_HEADERS_WAIT_S, end - time.monotonic())
        )
        await self._settle_popups(handle, end)
        issues: list[Issue] = []
        if handle in self._popups:
            self._popups.discard(handle)
            issues.append(Issue("unsupported_capability", POPUP_MESSAGE))
        self._typed_logins.discard(handle)
        state = BrowserPage(
            session=handle,
            page_state=self._next_page_state(handle),
            url=url,
            observed_at=_now_utc(),
            complete=not issues,
            http_status=http_status,
            retry_after_ms=retry_after_ms,
            signal_headers=signal_headers,
            no_store=no_store,
            private_response=private_response,
        )
        self._bodiless[handle] = url
        return ProviderResult("partial" if issues else "completed", state, tuple(issues))

    async def _observe_without_body(
        self, handle: str, url: str, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        """The observation of a session whose navigation ended in an error response without a body.

        It is the observation of an empty document at the response's address: no text and nothing listed, and for
        ``dom`` the serialization of an empty document. The browser's own error page is not read. No screenshot is
        taken, since it would show that error page.
        """
        started = time.monotonic()
        end = started + remaining(context.deadline_monotonic, self._navigation_timeout_s, started)
        issues: list[Issue] = []
        staged: list[BrowserRepresentation] = []
        if "dom" in request.include:
            transfer = _Transfer()
            found = await self._stage(context, _chunks(EMPTY_DOCUMENT), "text/html", end, transfer)
            if found is not None:
                staged.append(BrowserRepresentation("html", found))
            elif transfer.timed_out:
                issues.append(Issue("extraction_failed", DOM_FAILED_MESSAGE, outputs=_DOM))
        if "screenshot" in request.include:
            issues.append(Issue("unsupported_capability", NO_BODY_SCREENSHOT_MESSAGE, outputs=_SCREENSHOT))
        if self._is_lost(handle, None):
            return _lost()
        state = BrowserPage(
            session=handle,
            page_state=self._next_page_state(handle),
            url=url,
            observed_at=_now_utc(),
            complete=not issues,
            background_writes_refused=self._background(self._guards.get(handle)),
        )
        observed = Observation(page=state, text="" if "text" in request.include else None, staged=tuple(staged))
        issues.extend(self._refusal_issues(self._guards.get(handle)))
        issues.extend(self._late_issues(handle))
        return ProviderResult("partial" if issues else "completed", observed, tuple(issues))

    async def _downloaded(self, handle: str, page: Page, end: float) -> ProviderResult[BrowserPage]:
        """The answer to a navigation whose target was a download: the page as it was, under its page state.

        A session with no page yet answers with ``about:blank``, and the session still has no page.
        """
        url = page.url
        if _over_bound(url):
            return _too_long()
        if url == "about:blank":
            blank = BrowserPage(
                session=handle, page_state=self._states.get(handle, ""), url=url, observed_at=_now_utc(), complete=True
            )
            return ProviderResult("completed", blank)
        state = self._states.get(handle) or self._next_page_state(handle)
        current = BrowserPage(
            session=handle,
            page_state=state,
            url=url,
            observed_at=_now_utc(),
            complete=True,
            title=await self._title(page, end),
        )
        return ProviderResult("completed", current)

    async def _with_downloads[T](
        self,
        handle: str,
        context: ProviderExecutionContext,
        work: Coroutine[Any, Any, ProviderResult[T]],
        place: Callable[[T, tuple[BrowserDownload, ...], bool], T],
    ) -> ProviderResult[T]:
        """Run ``work``, an action of ``handle``, owning the downloads it starts, then wait for and keep them.

        Before the action, the worker's egress allowance is renewed to the page allowance plus the call's download
        limit. Its downloads are waited for until just before the call's deadline and staged through
        ``context.resources``; any that is not kept makes the answer ``partial``. Popups the action opened are closed
        once its downloads are settled. An action that answers without a value keeps none of its downloads, and says
        so.
        """
        downloads = self._downloads.get(handle)
        try:
            if downloads is None:
                raise KeyError(handle)
            await self._engine.renew_egress(handle, self._max_action_bytes + context.limits.max_download_bytes)
        except KeyError:
            work.close()
            return _lost()
        requests = self._requests.get(handle)
        if requests is not None:
            requests.clear()
        downloads.open(max_bytes=context.limits.max_download_bytes)
        self._popup_kinds[handle] = set()
        try:
            result = await work
            self._end_window(handle)
            if result.value is None:
                abandoned = downloads.abandon()
                return replace(result, issues=(*result.issues, *abandoned)) if abandoned else result
            deadline = context.deadline_monotonic
            end = deadline - min(DOWNLOAD_RESERVE_S, max(0.0, deadline - time.monotonic()) * DOWNLOAD_RESERVE_SHARE)
            kept, issues = await downloads.finish(
                context.resources, end, lambda page: self._close_held_popup(handle, cast("Page", page))
            )
            popups = await self._popup_issues(handle, end)
        finally:
            downloads.discard()
            self._release_held_popups(handle)
        if not kept and not issues and not popups:
            return result
        value = place(result.value, kept, bool(popups))
        outcome = "partial" if issues or popups or result.outcome == "partial" else result.outcome
        return ProviderResult(outcome, value, (*result.issues, *issues, *popups))

    def _end_window(self, handle: str) -> None:
        """End the running action's download window and close each popup it opened that started no download."""
        downloads = self._downloads.get(handle)
        if downloads is None:
            return
        downloads.close_window()
        for popup in list(self._held_popups.get(handle, [])):
            if popup not in downloads.pages:
                self._close_held_popup(handle, popup)

    def _close_held_popup(self, handle: str, popup: Page) -> None:
        """Close a popup the running action opened, noting how its answer reports it."""
        held = self._held_popups.get(handle, [])
        if popup not in held:
            return
        held.remove(popup)
        downloads = self._downloads.get(handle)
        try:
            blank = popup.url in ("", "about:blank")
        except Exception:  # noqa: BLE001 - a popup that cannot be read is reported as a popup
            blank = False
        # A popup that turned into a download never commits a document, and Chromium names its opener as the
        # download's page; so a popup closed still blank in a window in which a download started is that download's.
        downloaded = blank and downloads is not None and (popup in downloads.pages or downloads.started)
        self._popup_kinds.setdefault(handle, set()).add("download" if downloaded else "popup")
        self._close_popup(handle, popup)

    async def _popup_issues(self, handle: str, end: float) -> tuple[Issue, ...]:
        """Close what the action's popups left open, wait until ``end`` at most, and report them."""
        for popup in list(self._held_popups.get(handle, [])):
            self._close_held_popup(handle, popup)
        kinds = self._popup_kinds.pop(handle, set())
        if not kinds:
            return ()
        await self._settle_popups(handle, end)
        issues: list[Issue] = []
        if "popup" in kinds:
            issues.append(Issue("unsupported_capability", POPUP_MESSAGE))
        if "download" in kinds:
            issues.append(Issue("unsupported_capability", POPUP_DOWNLOAD_MESSAGE))
        return tuple(issues)

    def _release_held_popups(self, handle: str) -> None:
        """Close the popups of an action that did not report them; the next answer reports them."""
        held = self._held_popups.pop(handle, [])
        kinds = self._popup_kinds.pop(handle, set())
        if held or kinds:
            self._popups.add(handle)
        for popup in held:
            self._close_popup(handle, popup)

    def _on_download(self, handle: str, download: Download) -> None:
        """Pass a download the context announced to the handle's ``ActionDownloads``, traced to its request."""
        downloads = self._downloads.get(handle)
        if downloads is None:
            # The context is being detached; closing it deletes the download.
            return
        try:
            page_url = download.page.url
        except Exception:  # noqa: BLE001 - a page that cannot be read gives a page-generated download no address
            page_url = ""
        requests = self._requests.get(handle)
        try:
            requested, content_type = requests.lookup(download.url) if requests is not None else (None, None)
        except Exception:  # noqa: BLE001 - a download whose address cannot be read is classified by the collector
            requested, content_type = None, None
        downloads.on_download(download, page_url=page_url, requested_url=requested, content_type=content_type)

    async def _egress_spent(self, handle: str) -> bool:
        """True when the handle's worker has spent its egress allowance, so its proxy refuses for budget."""
        try:
            return await self._engine.egress_remaining(handle) <= 0
        except KeyError:
            return False

    def _late_issues(self, handle: str) -> tuple[Issue, ...]:
        downloads = self._downloads.get(handle)
        return () if downloads is None else downloads.drain_late()

    async def _ready(self, page: Page, request: Navigation, ready_by: float) -> Readiness:
        """Wait for the requested readiness until ``ready_by``."""
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        try:
            if request.wait_until == "selector":
                if request.selector is None:
                    return "invalid"
                valid = await asyncio.wait_for(
                    page.evaluate(_SELECTOR_VALID, request.selector), max(0.0, ready_by - time.monotonic())
                )
                if valid is not True:
                    return "invalid"
                found = await page.wait_for_function(
                    _SELECTOR_MATCHES,
                    arg=request.selector,
                    polling=SELECTOR_POLL_MS,
                    timeout=_milliseconds(ready_by - time.monotonic()),
                )
                try:
                    await found.dispose()
                except Exception as error:  # noqa: BLE001 - readiness was reached; the handle goes with the page
                    logger.info("a readiness handle could not be released (%s)", type(error).__name__)
            else:
                await page.wait_for_load_state(
                    _LOAD_STATES[request.wait_until], timeout=_milliseconds(ready_by - time.monotonic())
                )
        except TimeoutError, PlaywrightTimeoutError:
            return "timeout"
        except Exception as error:  # noqa: BLE001 - the page's own scripts can make the check fail
            logger.info("a browser readiness check failed (%s)", type(error).__name__)
            return "failed"
        return "ready"

    async def _title(self, page: Page, end: float) -> str | None:
        """The page's title cut to ``TITLE_CHARS`` code points, or None when it is empty or cannot be read before
        ``end``.

        ``TITLE_SCRIPT`` reads it in an isolated world of the main frame, where the page cannot replace the
        built-ins the cut relies on, over a CDP session of its own that is released in the background.
        """
        left = end - time.monotonic()
        if left <= 0:
            return None
        cdp: CDPSession | None = None
        try:
            async with asyncio.timeout(left):
                cdp = await self._new_cdp_session(page)
                context_id = await _main_world(cdp)
                read = await _send(
                    cdp,
                    "Runtime.callFunctionOn",
                    {
                        "functionDeclaration": TITLE_SCRIPT,
                        "executionContextId": context_id,
                        "arguments": [{"value": TITLE_CHARS}],
                        "returnByValue": True,
                    },
                )
            title = read["result"].get("value") if "exceptionDetails" not in read else None
        except Exception as error:  # noqa: BLE001 - no reply in time or a malformed one leaves no title
            logger.info("a browser page title could not be read (%s)", type(error).__name__)
            return None
        finally:
            if cdp is not None:
                self._release_later(cdp)
        if not isinstance(title, str):
            return None
        return title[:TITLE_CHARS] or None

    async def _settle_popups(self, handle: str, end: float) -> None:
        """Wait, until ``end`` at most, for the popups being closed for ``handle``."""
        closing = self._closing.get(handle)
        if closing:
            await asyncio.wait(set(closing), timeout=max(0.0, end - time.monotonic()))

    def _next_page_state(self, handle: str) -> str:
        """A new page state for ``handle``; the element handles of the previous one are dropped first."""
        self._drop_elements(handle)
        state = f"p{next(self._page_states)}"
        self._states[handle] = state
        return state

    def _drop_elements(self, handle: str) -> None:
        """Drop the element handles of ``handle``'s page state, and release their wrappers and CDP session."""
        self._elements.pop(handle, None)
        self._element_facts.pop(handle, None)
        session = self._element_sessions.pop(handle, None)
        if session is not None:
            self._release_later(session)

    def _release_later(self, cdp: CDPSession) -> None:
        task = asyncio.ensure_future(_cleanup(cdp))
        self._releases.add(task)
        task.add_done_callback(self._releases.discard)

    async def settle(self) -> None:
        """Wait for the background work of the controller: releases of CDP sessions and of downloads.

        That is every release of a CDP session, including those started meanwhile, and the cancellation and deletion
        of the downloads of each handle still attached. Each CDP release takes at most two cleanup steps of
        ``CDP_CLEANUP_S``; the provider waits for them at shutdown, once its sessions have ended, so none is left
        pending. A detached handle's downloads were waited for by ``detach``.
        """
        while self._releases:
            await asyncio.wait(set(self._releases))
        for downloads in list(self._downloads.values()):
            await downloads.settle()

    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        """Read the page's title, text, headings, links and elements, as ``request.include`` asks.

        ``dom`` stages the browser's serialization of the rendered DOM as ``text/html`` and ``screenshot`` a
        full-page PNG clipped to the screenshot limits, through ``context.resources``. An output the browser
        could not produce, one over the DOM limit, one clipped and one whose transfer stopped at the deadline each
        add an issue; one the resources refused is left out without an issue of its own, because the caller
        records what it refused. The observation races ``context.cancellation`` as a navigation does.
        """
        crashed = self._crash_event(request.session)
        return await _race(self._observe(request, context), context, "the observation was canceled", crashed)

    async def _observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        handle = request.session
        if self._is_lost(handle, None):
            return _lost()
        page = self._pages.get(handle)
        if page is None:
            return _failed("invalid_request", "the session has no page")
        if self._is_lost(handle, page):
            return _lost()
        current = page.url
        if _over_bound(current):
            return _too_long()
        if not _is_web(current):
            answered = self._bodiless.get(handle)
            if answered is None or not current.startswith(ERROR_PAGE_PREFIX):
                return _not_web()
            return await self._observe_without_body(handle, answered, request, context)
        self._bodiless.pop(handle, None)
        started = time.monotonic()
        end = started + remaining(context.deadline_monotonic, self._navigation_timeout_s, started)
        try:
            # While a login typed into the page is there, no field's value is read: the page may have moved it
            # into another field or changed the password field's type.
            arguments = {
                "max_chars": request.max_chars,
                "limit": COLLECT_LIMIT,
                "withhold_values": int(handle in self._typed_logins),
            }
            extracted = await self._extract(page, arguments, end)
        except TimeoutError:
            if self._is_lost(handle, page):
                return _lost()
            return _failed("timeout", "the page was not observed before the deadline", "timed_out")
        # The extraction's CDP session holds the listed elements' wrappers; it is kept only when they become the
        # new page state's handles, and released on every other path.
        kept = extracted.session if extracted is not None else None
        try:
            return await self._answer(handle, page, request, arguments, context, end, extracted)
        finally:
            if kept is not None and self._element_sessions.get(handle) is not kept:
                await _cleanup(kept)

    async def _answer(
        self,
        handle: str,
        page: Page,
        request: ObservationRequest,
        request_args: dict[str, int],
        context: ProviderExecutionContext,
        end: float,
        extracted: _Extracted | None,
    ) -> ProviderResult[Observation]:
        """The observation of an extracted page: its outputs staged, its content frames read and its new page state
        minted.

        A content frame that could not be read is named in an issue; one whose document did not load is counted
        and its origin logged, without an issue (PC-067)."""
        if self._is_lost(handle, page):
            return _lost()

        issues: list[Issue] = []
        undetermined = False
        parsed = parse_extraction(extracted.data) if extracted is not None else None
        if extracted is None or parsed is None:
            # The screenshot is sized from the extraction, so it is not taken either; the DOM does not need it.
            unextracted = tuple(part for part in _EXTRACTED_OUTPUTS if part in request.include)
            issues.append(Issue("extraction_failed", "the page's contents could not be extracted", outputs=unextracted))
        else:
            # Whether closed shadow roots hold content cannot be determined; that is reported only as a fact, which
            # the core turns into an issue or a capture condition (PC-067).
            undetermined = True
            if extracted.shadow_unread:
                issues.append(Issue("unsupported_capability", SHADOW_UNREAD_MESSAGE))
        staged = await self._stage_outputs(handle, page, parsed, request.include, context, end, issues)
        frames = _Frames()
        frame_outputs = any(part in request.include for part in _FRAME_OUTPUTS)
        if parsed is not None and len(page.frames) > 1 and frame_outputs:
            page_dom = any(item.representation == "html" for item in staged)
            frames = await self._read_frames(handle, page, request_args, request.include, page_dom, context, end)
            staged = (*staged, *frames.staged)
        # What object and embed elements show is not read either; they are named with the frames that were not, for
        # the same outputs. A screenshot shows them.
        embedded = extracted.embedded if frame_outputs and parsed is not None and extracted is not None else ()
        unread = [*frames.unread, *(origin_of(address) for address in embedded)]
        if unread:
            issues.append(Issue("unsupported_capability", UNREAD_FRAMES_MESSAGE.format(origins=_named(unread))))
        if frames.not_loaded:
            logger.info(
                "the browser did not load %d frame(s) from %s", len(frames.not_loaded), _named(frames.not_loaded)
            )
        if self._is_lost(handle, page):
            return _lost()
        await self._settle_popups(handle, end)
        # A detach while the popups settled has dropped the handle's page state; nothing may be kept for it.
        if self._is_lost(handle, page):
            return _lost()
        if handle in self._popups:
            self._popups.discard(handle)
            issues.append(Issue("unsupported_capability", POPUP_MESSAGE))

        url = page.url
        if _over_bound(url):
            return _too_long()
        if not _is_web(url):
            return _not_web()
        page_state = self._next_page_state(handle)
        state = BrowserPage(
            session=handle,
            page_state=page_state,
            url=url,
            observed_at=_now_utc(),
            complete=not issues,
            title=(parsed.title or None) if parsed is not None else None,
            background_writes_refused=self._background(self._guards.get(handle)),
        )
        if parsed is None or extracted is None:
            observed = Observation(page=state)
        else:
            observed = self._observation(handle, state, parsed, extracted.handles, request.include)
            if self._elements.get(handle):
                self._element_sessions[handle] = extracted.session
        observed = replace(
            observed,
            staged=staged,
            shadow_roots_undetermined=undetermined,
            frames=tuple(frames.contents),
            frames_not_loaded=len(frames.not_loaded),
        )
        # Requests the guard refused since the last answer are reported here, by method and origin only; they say
        # nothing about this observation's completeness.
        issues.extend(self._refusal_issues(self._guards.get(handle)))
        issues.extend(self._late_issues(handle))
        return ProviderResult("partial" if issues else "completed", observed, tuple(issues))

    async def _stage_outputs(
        self,
        handle: str,
        page: Page,
        parsed: Extraction | None,
        include: Sequence[str],
        context: ProviderExecutionContext,
        end: float,
        issues: list[Issue],
    ) -> tuple[BrowserRepresentation, ...]:
        """Stage the DOM and then the screenshot, as ``include`` asks, adding to ``issues`` what went wrong.

        The screenshot is sized from the extraction, so it is not taken when the page was not extracted.
        """
        staged: list[BrowserRepresentation] = []
        if "dom" in include and handle in self._typed_logins:
            # The page can copy a typed value into the document, such as a React input's value attribute.
            issues.append(Issue("unsupported_capability", LOGIN_DOM_MESSAGE, outputs=("dom",)))
        elif "dom" in include:
            found = await self._stage_dom(page, context, end, issues)
            if found is not None:
                staged.append(BrowserRepresentation("html", found))
        if "screenshot" in include and handle in self._typed_logins:
            issues.append(Issue("unsupported_capability", LOGIN_SCREENSHOT_MESSAGE, outputs=_SCREENSHOT))
        elif "screenshot" in include and parsed is not None and parsed.size is None:
            issues.append(Issue("extraction_failed", SIZE_UNKNOWN_MESSAGE, outputs=_SCREENSHOT))
        elif "screenshot" in include and parsed is not None and parsed.size is not None:
            width, height, cut = screenshot_clip(
                *parsed.size, self._scales.get(handle, 1.0), self._screenshot_max, self._max_screenshot_pixels
            )
            try:
                async with asyncio.timeout(max(0.0, end - time.monotonic())):
                    image = await page.screenshot(
                        type="png",
                        full_page=True,
                        clip={"x": 0, "y": 0, "width": width, "height": height},
                        timeout=_milliseconds(end - time.monotonic()),
                    )
            except Exception as error:  # noqa: BLE001 - reported as extraction_failed, without the error's text
                logger.info("a browser screenshot failed (%s)", type(error).__name__)
                issues.append(Issue("extraction_failed", SCREENSHOT_FAILED_MESSAGE, outputs=_SCREENSHOT))
            else:
                transfer = _Transfer()
                found = await self._stage(context, _chunks(image), "image/png", end, transfer)
                if found is None:
                    if transfer.timed_out:
                        issues.append(Issue("extraction_failed", SCREENSHOT_FAILED_MESSAGE, outputs=_SCREENSHOT))
                else:
                    staged.append(BrowserRepresentation("image", found))
                    if cut:
                        issues.append(
                            Issue(
                                "resource_limit",
                                CLIPPED_MESSAGE.format(width=width, height=height),
                                outputs=_SCREENSHOT,
                            )
                        )
        return tuple(staged)

    async def _stage_dom(
        self, page: Page, context: ProviderExecutionContext, end: float, issues: list[Issue]
    ) -> StagedResource | None:
        """The rendered DOM, serialized inside the browser and staged slice by slice; None when it was not staged.

        The DOM is held as one string in an isolated world of the page, so the service never receives more than
        the staging limit (``limits.max_temp_bytes``) and no page script can change it during the transfer. A DOM
        whose UTF-8 size exceeds the limit is refused before anything is transferred.
        """
        cdp: CDPSession | None = None
        try:
            try:
                async with asyncio.timeout(max(0.0, end - time.monotonic())):
                    cdp = await self._new_cdp_session(page)
                    context_id = await _main_world(cdp)
            except Exception as error:  # noqa: BLE001 - reported as extraction_failed, without the error's text
                logger.info("a browser DOM serialization failed (%s)", type(error).__name__)
                issues.append(Issue("extraction_failed", DOM_FAILED_MESSAGE, outputs=_DOM))
                return None
            return await self._stage_held_dom(cdp, context_id, context, end, issues)
        finally:
            if cdp is not None:
                await _cleanup(cdp)

    async def _stage_held_dom(
        self, cdp: CDPSession, context_id: int, context: ProviderExecutionContext, end: float, issues: list[Issue]
    ) -> StagedResource | None:
        """The DOM of the isolated world ``context_id``'s document, held there and staged slice by slice; None when
        it was not staged, with the reason added to ``issues`` unless the resources refused it."""
        limit = context.limits.max_temp_bytes
        transfer = _Transfer()
        try:
            async with asyncio.timeout(max(0.0, end - time.monotonic())):
                held = await _hold_dom(cdp, context_id)
        except Exception as error:  # noqa: BLE001 - reported as extraction_failed, without the error's text
            logger.info("a browser DOM serialization failed (%s)", type(error).__name__)
            issues.append(Issue("extraction_failed", DOM_FAILED_MESSAGE, outputs=_DOM))
            return None
        if held is None:
            issues.append(Issue("extraction_failed", NO_ROOT_MESSAGE, outputs=_DOM))
            return None
        holder, length, size = held
        if size > limit:
            issues.append(Issue("resource_limit", DOM_LIMIT_MESSAGE, outputs=_DOM))
            return None
        found = await self._stage(
            context, _dom_chunks(cdp, holder, length, limit, transfer), "text/html", end, transfer
        )
        if found is None:
            if transfer.exceeded:
                issues.append(Issue("resource_limit", DOM_LIMIT_MESSAGE, outputs=_DOM))
            elif transfer.failed or transfer.timed_out:
                issues.append(Issue("extraction_failed", DOM_FAILED_MESSAGE, outputs=_DOM))
        return found

    async def _read_frames(
        self,
        handle: str,
        page: Page,
        request_args: dict[str, int],
        include: Sequence[str],
        page_dom: bool,
        context: ProviderExecutionContext,
        end: float,
    ) -> _Frames:
        """Read the page's content frames as ``include`` asks, over a CDP session of their own, before ``end``
        less a reserve for the rest of the observation; a frame not read by then is named.

        Each frame is placed and read in one isolated world of its document, so its content is always labeled
        with the address of the document it came from: a frame that replaced its document since it was placed
        cannot be read, and is named instead. Every frame is read with the page's own extraction arguments; the
        core bounds the page and its frames together. A frame's DOM is staged when ``dom`` is included, the page's
        own DOM was staged (``page_dom``), which the core takes as the first DOM, and no login was typed into the
        page.
        """
        read = _Frames()
        cdp: CDPSession | None = None
        end -= min(FRAME_RESERVE_S, max(0.0, end - time.monotonic()) * FRAME_RESERVE_SHARE)
        try:
            try:
                async with asyncio.timeout(max(0.0, end - time.monotonic())):
                    cdp = await self._new_cdp_session(page)
                    main = await _main_frame(cdp)
                    documents = await _frame_documents(cdp)
                    documents.pop(main, None)
                    top_world = await _isolated_world(cdp, main)
                    top = parse_frame_place(await _call(cdp, FRAME_PLACE_SCRIPT, top_world))
                    if top is None:
                        raise _ExtractionFailed
                    worlds: dict[str, int] = {}
                    children: dict[str, tuple[FramePlace | None, str]] = {}
                    for frame, origin in documents.items():
                        try:
                            worlds[frame] = await _isolated_world(cdp, frame)
                            children[frame] = (
                                parse_frame_place(await _call(cdp, FRAME_PLACE_SCRIPT, worlds[frame])),
                                origin,
                            )
                        except Exception as error:  # noqa: BLE001 - a frame that went away is named, not read
                            logger.info("a browser frame could not be placed (%s)", type(error).__name__)
                            children[frame] = (None, origin)
            except Exception as error:  # noqa: BLE001 - no frame could be read; each is named by its address
                logger.info("a browser page's frames could not be listed (%s)", type(error).__name__)
                read.unread.extend(origin_of(frame.url) for frame in page.frames[1:])
                return read
            read.unread.extend(_unaccounted(page, documents))
            plan = _plan_frames(page.url, top, children)
            read.unread.extend(plan.unread)
            read.not_loaded.extend(plan.not_loaded)
            stage_dom = page_dom and "dom" in include and handle not in self._typed_logins
            for frame, label, inline in plan.reads:
                try:
                    async with asyncio.timeout(max(0.0, end - time.monotonic())):
                        data = await _frame_data(cdp, worlds[frame], request_args)
                    parsed = parse_extraction(data)
                    if parsed is None or has_unread_shadow_content(data):
                        raise _ExtractionFailed
                    if not (parsed.text.strip() or parsed.headings or parsed.links):
                        continue
                    read.contents.append(
                        FrameContent(
                            label,
                            inline,
                            text=parsed.text if "text" in include else None,
                            headings=_headings(parsed) if "headings" in include else (),
                            links=_links(parsed) if "links" in include else (),
                        )
                    )
                    if stage_dom:
                        problems: list[Issue] = []
                        found = await self._stage_held_dom(cdp, worlds[frame], context, end, problems)
                        if problems:
                            raise _ExtractionFailed
                        if found is not None:
                            read.staged.append(BrowserRepresentation("frame_html", found, label, inline))
                except Exception as error:  # noqa: BLE001 - a frame that could not be read is named by origin
                    logger.info("a browser frame could not be read (%s)", type(error).__name__)
                    read.unread.append(origin_of(label))
            return read
        finally:
            # Released in the background: the release can take two cleanup steps, which the answer does not wait for.
            if cdp is not None:
                self._release_later(cdp)

    async def _stage(
        self,
        context: ProviderExecutionContext,
        chunks: AsyncIterator[bytes],
        media_type: str,
        end: float,
        transfer: _Transfer,
    ) -> StagedResource | None:
        """``chunks`` staged through the context's resources before ``end``; None when staging refused or failed.

        ``transfer.timed_out`` says the deadline cut the staging short. A cancellation of the observation itself
        is not caught here.
        """
        try:
            async with asyncio.timeout(max(0.0, end - time.monotonic())):
                return await context.resources.stage(chunks, media_type)
        except TimeoutError:
            transfer.timed_out = True
            logger.info("staging a browser output reached the deadline")
            return None
        except Exception as error:  # noqa: BLE001 - the caller records what it published; no text is kept
            logger.info("staging a browser output failed (%s)", type(error).__name__)
            return None

    def _observation(
        self, handle: str, state: BrowserPage, parsed: Extraction, wrappers: list[str], include: Sequence[str]
    ) -> Observation:
        """The parsed extraction as an ``Observation`` of ``include``, recording the listed elements' wrappers."""
        elements: list[Element] = []
        if "elements" in include:
            mapped: dict[str, str] = {}
            facts: dict[str, ElementFacts] = {}
            for node_index, role, name, text, actions in parsed.elements:
                if node_index >= len(wrappers):
                    continue
                element_id = f"{state.page_state}:e{len(mapped) + 1}"
                mapped[element_id] = wrappers[node_index]
                found = parsed.facts.get(node_index)
                if found is not None:
                    facts[element_id] = found
                elements.append(Element(element_id, role, name, text, cast("Any", actions), found))
            if mapped:
                self._elements[handle] = mapped
                self._element_facts[handle] = facts
        return Observation(
            page=state,
            text=parsed.text if "text" in include else None,
            headings=_headings(parsed) if "headings" in include else (),
            links=_links(parsed) if "links" in include else (),
            elements=tuple(elements),
        )

    async def _extract(self, page: Page, request_args: dict[str, int], deadline: float) -> _Extracted | None:
        """Run the extraction over one CDP session of ``page``.

        None when the browser or the extraction failed; ``TimeoutError`` when the extraction did not answer by
        ``deadline``. The extraction's own remote objects are released before it answers. Its CDP session, which
        holds the listed elements' wrappers in ``ELEMENT_GROUP``, is handed to the caller with the answer; on every
        other path its objects are released and it is detached here.
        """
        cdp: CDPSession | None = None
        handed = False
        try:
            try:
                async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                    cdp = await self._new_cdp_session(page)
                    data, handles = await _evaluate(cdp, request_args)
                    await _release_group(cdp, OBJECT_GROUP)
            except TimeoutError:
                raise
            except Exception as error:  # noqa: BLE001 - reported as extraction_failed, without the error's text
                logger.info("a browser observation failed (%s)", type(error).__name__)
                return None
            handed = True
            return _Extracted(
                data,
                handles,
                has_open_shadow_root(data),
                has_unread_shadow_content(data),
                cdp,
                embedded_addresses(data),
            )
        finally:
            if cdp is not None and not handed:
                await _cleanup(cdp)

    async def _new_cdp_session(self, page: Page) -> CDPSession:
        """A CDP session of ``page``. One the browser creates after the caller stopped waiting is detached."""
        creating = asyncio.ensure_future(page.context.new_cdp_session(page))
        try:
            return await asyncio.shield(creating)
        except BaseException:
            if not creating.done():
                creating.add_done_callback(self._detach_late)
            raise

    def _detach_late(self, creating: asyncio.Future[CDPSession]) -> None:
        if creating.cancelled() or creating.exception() is not None:
            return
        self._release_later(creating.result())

    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        """Perform one typed action on the handle's page with trusted input, under the write guard (TC-059).

        ``request.authorized_effect_handle`` is the core's classification of the action; one that cannot be decoded
        or does not fit the action is refused before anything happens. The element's facts are read again and an
        element that changed since it was observed is stale. ``fill_login`` types only while the main frame's
        origin and the element's frame origin are the login's origin, and opens no network allowance; any other
        action runs under its class's allowance. The value of ``request.secret_value`` reaches only the browser's
        text input, never a log, issue or answer.

        The answer reports the action's effect: ``observed`` when the page navigated or changed, the page scrolled
        or the field took the value; ``none`` when nothing changed; ``uncertain`` when a request was refused during
        the action or the change could not be read. A navigation gives a new page state; otherwise the page state,
        and its element handles, stay current. The requests the guard refused since the last answer are reported
        as one ``access_restricted`` issue. An action after which the browser was lost, or whose page cannot be
        represented, answers ``interrupted`` with its effect uncertain. Actions are never retried. The files the
        action downloads are listed in its page's ``downloads``, and downloads that started while no action was
        running are reported as one ``access_restricted`` issue.
        """
        crashed = self._crash_event(request.session)
        result = await _race(self._interact(request, context), context, "the action was canceled", crashed)
        if result.outcome == "interrupted" and result.value is None and crashed.is_set():
            return self._uncertain(request.session, "the browser was lost")
        if result.outcome == "cancelled":
            reason = Issue("cancelled", UNCERTAIN_MESSAGE.format(reason="the action was canceled"))
            return replace(result, issues=(reason,))
        return result

    async def _interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        handle, action = request.session, request.action
        try:
            allowed = decode_effect_handle(request.authorized_effect_handle)
        except ValueError:
            return _failed("unauthorized", "the action has no valid authorization of its effect")
        problem = _allowance_problem(action, allowed, request.secret_value)
        if problem is not None:
            return _failed("unauthorized", problem)
        if self._is_lost(handle, None):
            return _lost()
        page = self._pages.get(handle)
        if page is None:
            return _failed("invalid_request", "the session has no page")
        guard = self._guards.get(handle)
        if guard is None or self._is_lost(handle, page):
            return _lost()
        if self._states.get(handle) != request.page_state:
            return _failed("stale_handle", STALE_STATE_MESSAGE)
        started = time.monotonic()
        end = started + remaining(context.deadline_monotonic, self._navigation_timeout_s, started)
        target: _Target | None = None
        element_id = getattr(action, "element", None)
        if element_id is not None:
            found = await self._target(handle, element_id, end)
            if isinstance(found, ProviderResult):
                return found
            target = found
        if isinstance(action, FillLogin):
            assert target is not None  # noqa: S101 - fill_login always names an element
            if origin_of(page.url) != allowed.login_origin or target.facts.frame_origin != allowed.login_origin:
                return _failed("unauthorized", LOGIN_ORIGIN_MESSAGE)
        return await self._with_downloads(
            handle, context, self._act(handle, page, guard, request, allowed, target, end), _interaction_downloads
        )

    async def _target(self, handle: str, element_id: str, end: float) -> _Target | ProviderResult[Any]:
        """The current page state's element ``element_id``, with its facts read again; stale when they changed."""
        wrapper = self._elements.get(handle, {}).get(element_id)
        stored = self._element_facts.get(handle, {}).get(element_id)
        cdp = self._element_sessions.get(handle)
        if wrapper is None or stored is None or cdp is None:
            return _failed("stale_handle", STALE_ELEMENT_MESSAGE)
        read = await _element_call(cdp, wrapper, "facts", None, end)
        if read is _CALL_FAILED or parse_facts(read) != stored:
            return _failed("stale_handle", STALE_ELEMENT_MESSAGE)
        return _Target(wrapper, cdp, stored)

    async def _act(
        self,
        handle: str,
        page: Page,
        guard: WriteGuard,
        request: InteractionRequest,
        allowed: Allowed,
        target: _Target | None,
        end: float,
    ) -> ProviderResult[InteractionResult]:
        action = request.action
        own: CDPSession | None = None
        probe: _Probe | None = None
        watch = _Watch(page, on_commit=guard.end_allowance)
        try:
            if target is not None:
                cdp = target.cdp
            else:
                try:
                    async with asyncio.timeout(max(0.0, end - time.monotonic())):
                        cdp = own = await self._new_cdp_session(page)
                except Exception as error:  # noqa: BLE001 - nothing was done; the page could not be reached
                    logger.info("a browser action could not reach its page (%s)", type(error).__name__)
                    return _failed("interrupted", "the page could not be reached for the action", "interrupted")
            probe = await self._probe(page, end)
            refused_before = guard.foreground_refused
            # fill_login only types; the login form's submission is a separate action with its own allowance.
            window = Allowed("read") if isinstance(action, FillLogin) else allowed
            with guard.allow(window):
                try:
                    problem = await _perform(cdp, page, action, target, request.secret_value, end)
                except Exception as error:  # noqa: BLE001 - input stopped part way; what it did is unknown
                    logger.info("a browser action's input failed (%s)", type(error).__name__)
                    return self._uncertain(handle, "its input could not be completed")
                if problem is not None:
                    return _failed("invalid_request", problem)
                await watch.settle(page, end)
            # The action has settled: a download that starts from now on is not the action's.
            self._end_window(handle)
            return await self._answer_action(handle, page, guard, request, target, probe, watch, refused_before, end)
        finally:
            watch.close()
            if probe is not None:
                self._release_later(probe.cdp)
            if own is not None:
                self._release_later(own)

    async def _answer_action(
        self,
        handle: str,
        page: Page,
        guard: WriteGuard,
        request: InteractionRequest,
        target: _Target | None,
        probe: _Probe | None,
        watch: _Watch,
        refused_before: int,
        end: float,
    ) -> ProviderResult[InteractionResult]:
        action = request.action
        if self._is_lost(handle, page):
            return self._uncertain(handle, "the browser was lost")
        url = page.url
        if watch.committed.is_set() and not _over_bound(url) and url.startswith(ERROR_PAGE_PREFIX):
            # The action led to a page that could not be loaded, as a failed navigation does: the session stays,
            # and the old page's elements are gone.
            self._drop_elements(handle)
            self._states.pop(handle, None)
            self._typed_logins.discard(handle)
            failure = Issue("network_error", "the page the action led to could not be loaded")
            self._background(guard)
            return ProviderResult("failed", None, (failure, *self._refusal_issues(guard), *self._late_issues(handle)))
        if watch.committed.is_set() and (_over_bound(url) or not _is_web(url)):
            return self._uncertain(handle, "the page it led to cannot be represented")
        counts = await _read_probe(probe, end) if probe is not None else None
        if watch.committed.is_set() and counts is None:
            # The probe's document is gone: the main frame loaded a new one, which holds no typed login.
            self._typed_logins.discard(handle)
        took_value: bool | None = None
        if isinstance(action, (Fill, FillLogin)) and target is not None and not watch.committed.is_set():
            value = action.value if isinstance(action, Fill) else request.secret_value or ""
            took = await _element_call(target.cdp, target.wrapper, "length", utf16_length(value), end)
            took_value = took is True
        if isinstance(action, FillLogin) and target is not None and not watch.committed.is_set():
            # Whatever the field now holds, the login's characters were sent to the page.
            self._typed_logins.add(handle)
        # Background writes (TC-059) are refused too, but they do not make the action's effect uncertain.
        refused = guard.foreground_refused - refused_before
        effect: Literal["observed", "uncertain", "none"]
        if refused:
            effect = "uncertain"
        elif watch.committed.is_set() or isinstance(action, Select):
            effect = "observed"
        elif took_value is not None:
            effect = "observed" if took_value else "uncertain"
        elif counts is None:
            effect = "uncertain"
        else:
            effect = "observed" if any(counts) else "none"
        state = self._next_page_state(handle) if watch.committed.is_set() else request.page_state
        issues: list[Issue] = []
        if watch.timed_out:
            issues.append(Issue("timeout", "the page the action led to did not finish loading before the deadline"))
        issues.extend(self._refusal_issues(guard))
        issues.extend(self._late_issues(handle))
        current = BrowserPage(
            session=handle,
            page_state=state,
            url=url,
            observed_at=_now_utc(),
            complete=not watch.timed_out,
            title=await self._title(page, end),
            background_writes_refused=self._background(guard),
        )
        result = InteractionResult(page=current, effect=effect, irreversible=False)
        return ProviderResult("partial" if issues else "completed", result, tuple(issues))

    def _refusal_issues(self, guard: WriteGuard | None) -> tuple[Issue, ...]:
        if guard is None:
            return ()
        refusals, dropped = guard.drain()
        if not refusals and not dropped:
            return ()
        return (Issue("access_restricted", summary(refusals, dropped)),)

    def _background(self, guard: WriteGuard | None) -> int:
        """How many background writes (TC-059) the guard refused since the last answer; logged, never an issue."""
        if guard is None:
            return 0
        count, origins = guard.drain_background()
        if count:
            logger.info("the browser refused %d background write(s) to %s", count, ", ".join(origins))
        return count

    def _uncertain(self, handle: str, reason: str) -> ProviderResult[InteractionResult]:
        """An ``interrupted`` answer for an action that leaves no page state to report; its effect is uncertain."""
        self._drop_elements(handle)
        self._states.pop(handle, None)
        self._background(self._guards.get(handle))
        issues = (
            Issue("interrupted", UNCERTAIN_MESSAGE.format(reason=reason)),
            *self._refusal_issues(self._guards.get(handle)),
            *self._late_issues(handle),
        )
        return ProviderResult("interrupted", None, issues)

    async def _probe(self, page: Page, end: float) -> _Probe | None:
        """A probe of the page's changes during an action, or None when it could not be installed."""
        cdp: CDPSession | None = None
        try:
            async with asyncio.timeout(max(0.0, end - time.monotonic())):
                cdp = await self._new_cdp_session(page)
                context_id = await _main_world(cdp)
                made = await _send(
                    cdp,
                    "Runtime.callFunctionOn",
                    {
                        "functionDeclaration": PROBE_SCRIPT,
                        "executionContextId": context_id,
                        "returnByValue": False,
                        "objectGroup": OBJECT_GROUP,
                    },
                )
            object_id = made.get("result", {}).get("objectId")
            if "exceptionDetails" in made or not isinstance(object_id, str):
                raise _ExtractionFailed
            return _Probe(cdp, object_id)
        except Exception as error:  # noqa: BLE001 - without a probe the effect is read as uncertain
            logger.info("a browser action's probe could not be installed (%s)", type(error).__name__)
            if cdp is not None:
                self._release_later(cdp)
            return None

    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        """A PNG of the handle's current page state: its viewport, its full page, a region or an element.

        The clip is computed in the document's CSS pixels from the page's geometry, read in an isolated world, or
        from the element's box, read through its wrapper; it is cut to the page and then to the screenshot limits,
        and each cut adds a ``resource_limit`` issue. A region or element wholly outside the page is
        ``invalid_request``, an older page state or an element that changed since it was observed ``stale_handle``.
        No screenshot is taken while a login typed into the page is on it. The image is staged through
        ``context.resources``.

        The page is never scrolled. A clip inside the viewport is captured without resizing it, and the page state
        stays current. A clip beyond it is captured with the viewport enlarged; a page that changes its document
        meanwhile moves to a new page state, whose element IDs are those of a new observation.
        """
        crashed = self._crash_event(request.session)
        return await _race(self._screenshot(request, context), context, "the screenshot was canceled", crashed)

    async def _screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        handle = request.session
        if self._is_lost(handle, None):
            return _lost()
        page = self._pages.get(handle)
        if page is None:
            return _failed("invalid_request", "the session has no page")
        if self._is_lost(handle, page):
            return _lost()
        if self._states.get(handle) != request.page_state:
            return _failed("stale_handle", STALE_STATE_MESSAGE)
        if _over_bound(page.url):
            return _too_long()
        if not _is_web(page.url):
            return _not_web()
        if handle in self._typed_logins:
            return _failed("unsupported_capability", LOGIN_SCREENSHOT_MESSAGE)
        if request.region is not None and request.region.reference is not None:
            return _failed("unsupported_capability", REFERENCE_UNSUPPORTED_MESSAGE)
        started = time.monotonic()
        end = started + remaining(context.deadline_monotonic, self._navigation_timeout_s, started)
        geometry = await self._geometry(page, end)
        if geometry is None:
            if self._is_lost(handle, page):
                return _lost()
            return _failed("extraction_failed", GEOMETRY_FAILED_MESSAGE)
        scale = self._scales.get(handle, 1.0)
        target = request.target
        rect: Rect
        if target == "viewport":
            rect = Rect(geometry.scroll_x, geometry.scroll_y, geometry.viewport_width, geometry.viewport_height)
        elif target == "full_page":
            rect = Rect(0, 0, geometry.width, geometry.height)
        elif target == "region" and request.region is not None:
            rect = region_rect(request.region, geometry, scale)
        elif target == "element" and request.element is not None:
            found = await self._target(handle, request.element, end)
            if isinstance(found, ProviderResult):
                return found
            box = element_rect(await _element_call(found.cdp, found.wrapper, "box", None, end))
            if isinstance(box, ProviderResult):
                return box
            rect = box
        else:
            return _failed("invalid_request", f"a {target} screenshot needs its {target}")
        word = _TARGET_WORDS.get(target, target)
        visible = visible_part(rect, geometry)
        if visible is None:
            return _failed("invalid_request", OUTSIDE_MESSAGE.format(target=word))
        issues: list[Issue] = []
        if visible != rect:
            issues.append(
                Issue(
                    "resource_limit",
                    CUT_MESSAGE.format(
                        target=word, width=visible.width, height=visible.height, x=visible.x, y=visible.y
                    ),
                )
            )
        clip, clipped = bounded_clip(visible, scale, self._screenshot_max, self._max_screenshot_pixels)
        if clipped:
            issues.append(Issue("resource_limit", CLIPPED_MESSAGE.format(width=clip.width, height=clip.height)))
        in_view = (
            clip.x >= geometry.scroll_x
            and clip.y >= geometry.scroll_y
            and clip.x + clip.width <= geometry.scroll_x + geometry.viewport_width
            and clip.y + clip.height <= geometry.scroll_y + geometry.viewport_height
        )
        exact = capture_clip(request.region, clip, scale)
        if in_view:
            staged = await self._take(page, exact, scale, False, context, end)
            changed = False
        else:
            staged, changed = await self._take_beyond(page, exact, scale, context, end)
        if self._is_lost(handle, page):
            return _lost()
        # A page that changed while the enlarged viewport was captured is a new page state; its element IDs are gone.
        page_state = self._next_page_state(handle) if changed else request.page_state
        if staged is None:
            return _failed("extraction_failed", SCREENSHOT_FAILED_MESSAGE)
        issues.extend(self._refusal_issues(self._guards.get(handle)))
        state = BrowserPage(
            session=handle,
            page_state=page_state,
            url=page.url,
            observed_at=_now_utc(),
            complete=visible == rect and not clipped,
            title=await self._title(page, end),
            background_writes_refused=self._background(self._guards.get(handle)),
        )
        return ProviderResult("partial" if issues else "completed", Screenshot(state, staged), tuple(issues))

    async def _geometry(self, page: Page, end: float) -> PageGeometry | None:
        """The page's size, viewport and scroll position, read in an isolated world; None when unreadable."""
        cdp: CDPSession | None = None
        try:
            async with asyncio.timeout(max(0.0, end - time.monotonic())):
                cdp = await self._new_cdp_session(page)
                context_id = await _main_world(cdp)
                read = await _send(
                    cdp,
                    "Runtime.callFunctionOn",
                    {"functionDeclaration": GEOMETRY_SCRIPT, "executionContextId": context_id, "returnByValue": True},
                )
        except Exception as error:  # noqa: BLE001 - an unreadable size is reported without the error's text
            logger.info("a browser page's geometry could not be read (%s)", type(error).__name__)
            return None
        finally:
            if cdp is not None:
                self._release_later(cdp)
        if "exceptionDetails" in read:
            return None
        return parse_geometry(read.get("result", {}).get("value"))

    async def _take_beyond(
        self, page: Page, clip: Clip, scale: float, context: ProviderExecutionContext, end: float
    ) -> tuple[StagedResource | None, bool]:
        """``_take`` of a clip beyond the viewport, and whether the page changed while it was taken.

        The viewport is enlarged for the capture, and a page may change its document when it notices; a probe counts
        the document's mutations meanwhile. A probe that could not be installed or read is taken as a change.
        """
        probe = await self._probe(page, end)
        try:
            staged = await self._take(page, clip, scale, True, context, end)
            counts = await _read_probe(probe, end) if probe is not None else None
        finally:
            if probe is not None:
                self._release_later(probe.cdp)
        return staged, counts is None or counts[0] > 0

    async def _take(
        self, page: Page, clip: Clip, scale: float, beyond: bool, context: ProviderExecutionContext, end: float
    ) -> StagedResource | None:
        """A PNG of ``clip`` in document coordinates, staged; None when it could not be taken or staged.

        It is taken with ``Page.captureScreenshot`` at the profile's device scale factor, so the page is never
        scrolled. A clip ``beyond`` the viewport is captured with the viewport enlarged for the capture, which the
        page can notice as resize events; a clip inside it has no effect on the page.
        """
        cdp: CDPSession | None = None
        try:
            async with asyncio.timeout(max(0.0, end - time.monotonic())):
                cdp = await self._new_cdp_session(page)
                taken = await _send(
                    cdp,
                    "Page.captureScreenshot",
                    {
                        "format": "png",
                        "clip": {"x": clip.x, "y": clip.y, "width": clip.width, "height": clip.height, "scale": scale},
                        "captureBeyondViewport": beyond,
                    },
                )
            image = base64.b64decode(taken["data"], validate=True)
        except Exception as error:  # noqa: BLE001 - reported as extraction_failed, without the error's text
            logger.info("a browser screenshot failed (%s)", type(error).__name__)
            return None
        finally:
            if cdp is not None:
                self._release_later(cdp)
        return await self._stage(context, _chunks(image), "image/png", end, _Transfer())
