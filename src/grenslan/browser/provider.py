"""The browser provider (PC-026, PC-027, PC-029, PC-037): one confined worker per session, probed at startup.

Each session gets its own engine handle, a fresh ``secrets.token_hex(16)``
that is also the session handle, so no worker, context, proxy or byte budget
is ever shared between sessions. A session is refused, not queued, when
``max_sessions`` workers are already reserved; the slot is taken before the
first ``await`` so racing creates cannot overshoot it. A session ends
``closed`` when closed or shut down, ``expired`` when its lifetime backstop
fires and ``interrupted`` when its browser is lost; it is never relaunched.
Ending detaches its context and terminates its worker before the slot is
released, and the final state of the most recent sessions is kept so a
repeated close returns it.

``initialize`` runs one probe: it launches the default profile's worker and,
for every allowed profile, opens a context and compares what a real page
reports with the profile's user agent and the engine's version, or, for a
persona profile, with the persona it claims (PC-028). A persona is applied
when the engine starts, so each persona other than the default profile's is
checked in a worker of its own, stopped once checked. Any failure leaves the
provider unavailable with one issue naming the step or every rejected
profile. The default profile's worker is stopped in the background, and
``shutdown`` waits for that stop.

The implementation's ``adapter_settings`` may name an operator-installed
Chromium executable and its SHA-256 (``executable_path``,
``executable_sha256``), checked when the instance is created and again
before each launch (``executable``), declare that it applies personas
(``personas``), only then may an allowed profile carry one, and declare
that it cannot act on pages (``interact: false``), which leaves
``browser.interact`` undeclared.

When the instance has a ``private_ca_ref``, ``initialize`` reads it before the probe and every worker then
trusts those certificates in addition to Chromium's public roots; a reference that cannot be used leaves the
provider unavailable. The certificates live in a private temporary directory that ``shutdown`` removes.

Engine and controller are chosen from a fixed table; nothing is loaded by
name. Playwright and the worker module are imported only when an instance is
created, so this module imports without the optional ``browser`` extra.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import anyio

from grenslan import __version__, temp_directories
from grenslan.browser.controller import (
    CONTROLLER_ID,
    DEFAULT_MAX_ACTION_BYTES,
    DEFAULT_MAX_DOWNLOADS_PER_ACTION,
    SUPPORTED_ENGINES,
    SUPPORTED_PROFILE_PROPERTIES,
    PlaywrightController,
)
from grenslan.browser.engine import ENGINE_ID, ChromiumEngine
from grenslan.browser.executable import PinnedExecutable
from grenslan.browser.profiles import (
    desktop_identity_problem,
    identity_problem,
    is_desktop,
    launch_key,
    persona_identity_problem,
    profile_from_config,
    select_profile,
    user_agent_problem,
)
from grenslan.browser.remote import RemoteController
from grenslan.config.secrets import SecretUnavailable
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    BrowserPage,
    BrowserProfile,
    BrowserSession,
    BrowserSessionRequest,
    CapabilityDeclaration,
    EngineHandle,
    EngineLaunch,
    Health,
    InteractionRequest,
    InteractionResult,
    Issue,
    IssueCode,
    LifecycleContext,
    Navigation,
    Observation,
    ObservationRequest,
    Outcome,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    Screenshot,
    ScreenshotRequest,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings

__all__ = ["IMPLEMENTATION_ID", "BrowserProvider", "create", "implementation"]

IMPLEMENTATION_ID = "browser"
MANIFEST = Path(__file__).with_name("browser.manifest.json")
SUPPORTED_PLATFORMS = ("linux-x86_64",)
KNOWN_LIMITATIONS = (
    "Profiles may set only these properties: " + ", ".join(SUPPORTED_PROFILE_PROPERTIES) + ".",
    "A profile presents the engine as a desktop Chrome of its own version on Linux: the user agent, the client "
    "hints and navigator.webdriver. Pages are drawn in software, which a page can measure.",
    "A profile with identity engine keeps the engine's own user agent, which names HeadlessChrome.",
    "Destinations whose certificates chain to a private CA are not trusted unless the operator approves that CA "
    "with browser.private_ca_ref; otherwise browsers trust only Chromium's built-in public roots.",
    "max_memory_bytes is not enforced for browser workers (G13); each browser process is limited to "
    "a 2 GiB data segment and a 512 MB JavaScript heap.",
    "A session whose browser is lost ends interrupted and is never relaunched.",
)
NAVIGATION_LIMITATIONS = (
    "A browser session has one page; a popup the page opens is closed and reported.",
    "Selector readiness looks only in the main frame, never inside frames or shadow roots.",
)
OBSERVATION_LIMITATIONS = (
    "Open shadow roots are read as part of the page; closed shadow roots cannot be located, so whether a page has "
    "content in them is undetermined.",
    "Rendered child frames are read in isolated worlds of their own, at most 16 to a depth of 3, and returned "
    "labeled with their URLs; hidden frames are not read, frames whose document did not load are counted, and "
    "frames that could not be read are named by origin. A frame inside a shadow root cannot be placed and is "
    "always named.",
    "Password fields are listed without their value and without a fill action.",
    "The extraction runs in an isolated JavaScript world that shares the page's document but not its scripts; "
    "the page still controls its own document.",
)
INTERACTION_LIMITATIONS = (
    "Every request that would change data on a server is refused outside the allowance of the action running at "
    "that moment; service workers are blocked, WebSockets refused, and the HTTP cache is not used.",
    "A site that changes state through a plain GET request is not stopped by the write guard.",
    "A refused beacon, or a refused request to another site or to a host the operator listed, is a background "
    "write: it is counted, not reported as an issue. A request to another site that loads part of the page's "
    "content is counted the same way, so that content can be missing from an answer that is not partial. "
    "While an action submits a form or logs in, only a refused beacon is a background write.",
    "Elements inside frames or shadow roots cannot be acted on.",
    "A login is typed only into a form with one password field and a username field; a sign-in button that is "
    "not a submit button, a login without a form, and multi-factor prompts or CAPTCHAs are not supported.",
    "Actions are never retried.",
)
SCREENSHOT_LIMITATIONS = (
    "Screenshots are PNG images of the current page state, taken without scrolling the page; a capture reaching "
    "beyond the viewport (a full page, or a region or element outside it) enlarges the viewport for the capture, "
    "which the page can notice as resize events. A page that changes its document meanwhile moves to a new page "
    "state, and its earlier element IDs are stale.",
    "Each screenshot is cut to the browser's screenshot limits: at most max_screenshot_pixels device pixels, and "
    "each side within the worker's screenshot size.",
    "A region of an earlier artifact is not supported; regions are in points (CSS pixels of the page), pixels "
    "(image pixels) or normalized fractions of the page.",
    "No screenshot is taken while a login typed into the page is on it.",
)
# The implementation's adapter_settings (PC-026): an operator-installed Chromium executable pinned by SHA-256,
# whether it applies engine-level personas (PC-028) and whether it can carry out page interaction. Without them the
# pinned browser is launched. ``startup_timeout_ms`` is the longest a browser worker may take to start, for
# the start-up probe and for every session; a session's worker also ends at its request's deadline.
SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "executable_path": {"type": "string", "pattern": "^/", "maxLength": 4096},
        "executable_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "personas": {"type": "boolean"},
        "interact": {"type": "boolean"},
        "startup_timeout_ms": {"type": "integer", "minimum": 1000, "maximum": 600000},
    },
    "dependentRequired": {
        "executable_path": ["executable_sha256"],
        "executable_sha256": ["executable_path"],
    },
}

# Time kept back from the lifecycle deadline for stopping the probe's worker.
PROBE_STOP_RESERVE_S = 1.0
DEFAULT_STARTUP_TIMEOUT_MS = 30000
# Time the start-up allowance adds to the probe's worker starts for its profile checks (PC-010).
PROBE_CHECK_MARGIN_S = 15.0
# How many ended sessions' final states are kept for repeated closes.
FINAL_STATES_KEPT = 1024

_ENGINES = {ENGINE_ID: ChromiumEngine}
_CONTROLLERS = {CONTROLLER_ID: SUPPORTED_ENGINES}

logger = logging.getLogger(__name__)

FinalState = Literal["closed", "expired", "interrupted"]


def _issue(code: IssueCode, message: str, *, retryable: bool = False) -> Issue:
    return Issue(code, message[:MAX_ISSUE_MESSAGE_CHARS] or code, retryable=retryable)


def _failed(code: IssueCode, message: str, outcome: Outcome = "failed", **options: Any) -> ProviderResult[Any]:
    return ProviderResult(outcome, None, (_issue(code, message, **options),))


def _ended() -> ProviderResult[Any]:
    return _failed("interrupted", "the browser session has ended", "interrupted")


def _unavailable(code: IssueCode, message: str) -> Health:
    return Health(state="unavailable", unavailable_capabilities=("browser.session",), issues=(_issue(code, message),))


def _unsuccessful(result: ProviderResult[Any]) -> ProviderResult[Any]:
    """An engine or controller failure as this provider's result, with its outcome and issues."""
    return ProviderResult(result.outcome, None, result.issues)


async def _wait_out(future: asyncio.Future[BrowserSession]) -> BrowserSession:
    """Wait for ``future`` even if this task is canceled meanwhile; then re-raise that cancellation.

    Once canceled, the wait goes on in a shielded cancel scope: an anyio cancel scope re-delivers its
    cancellation on every event loop cycle, so catching it and waiting again would spin. The original
    cancellation is re-raised so the scope that sent it recognizes it.
    """
    canceled: asyncio.CancelledError | None = None
    while not future.done():
        try:
            if canceled is None:
                await asyncio.shield(future)
            else:
                with anyio.CancelScope(shield=True):
                    await asyncio.wait((future,))
        except asyncio.CancelledError as error:
            canceled = canceled or error
    if canceled is not None:
        raise canceled
    return future.result()


async def _quietly(step: str, call: Awaitable[Any]) -> None:
    """Run a cleanup step; a failure is logged by type only, since its text may carry page or system details."""
    try:
        await call
    except Exception as error:  # noqa: BLE001 - cleanup continues past a failing step
        logger.warning("browser cleanup: %s failed (%s)", step, type(error).__name__)


@dataclass(eq=False)
class _Session:
    """A reserved slot: launching until ``opened``, ending once ``ending`` is set."""

    handle: str
    profile_id: str
    transient: bool
    opened: bool = False
    backstop: asyncio.TimerHandle | None = None
    ending: asyncio.Task[BrowserSession] | None = None


class BrowserProvider:
    """A ``BrowserProvider`` offering ``browser.session``, ``browser.navigate``, ``browser.observe`` and
    ``browser.interact`` over one engine and controller."""

    def __init__(
        self,
        *,
        settings: Mapping[str, Any],
        profiles: Mapping[str, BrowserProfile],
        engine: ChromiumEngine,
        controller: RemoteController | PlaywrightController,
        private_ca: Callable[[], str] | None = None,
        interact: bool = True,
        startup_allowance: float | None = None,
    ) -> None:
        """``interact`` false leaves ``browser.interact`` undeclared, for a browser that cannot act on pages.

        ``startup_allowance`` is the longest the start-up probe may take, in seconds, declared to the core as
        the instance's start-up allowance.
        """
        self._settings = settings
        self._startup_allowance = startup_allowance
        self._interact = interact
        self._read_private_ca = private_ca
        self._ca_directory: Path | None = None
        self._profiles = profiles
        self._engine = engine
        self._controller = controller
        engine.on_lost = self._lost
        self._sessions: dict[str, _Session] = {}
        self._final: OrderedDict[str, BrowserSession] = OrderedDict()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._health = Health(state="uninitialized")
        self._closed = False
        self.probe_startup_seconds: float | None = None

    # Lifecycle

    @property
    def startup_timeout_seconds(self) -> float | None:
        """The start-up allowance: the probe's worker starts, stopping them and its profile checks (PC-010)."""
        return self._startup_allowance

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="browser",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=(
                CapabilityDeclaration(capability="browser.session", limitations=KNOWN_LIMITATIONS),
                CapabilityDeclaration(capability="browser.navigate", limitations=NAVIGATION_LIMITATIONS),
                CapabilityDeclaration(capability="browser.observe", limitations=OBSERVATION_LIMITATIONS),
                *(
                    (CapabilityDeclaration(capability="browser.interact", limitations=INTERACTION_LIMITATIONS),)
                    if self._interact
                    else ()
                ),
                CapabilityDeclaration(capability="browser.screenshot", limitations=SCREENSHOT_LIMITATIONS),
            ),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        if self._read_private_ca is not None:
            await temp_directories.sweep("grenslan-browser-ca")
        self._health = self._trust_private_ca() or await self._probe(context)
        if self._health.state != "ready":
            return ProviderResult("failed", self._health, self._health.issues)
        return ProviderResult("completed", self._health)

    async def health(self, context: LifecycleContext) -> Health:
        if self._health.state == "ready" and (changed := await self._engine.executable_problem()) is not None:
            return _unavailable("provider_unavailable", changed)
        if self._health.state == "ready" and len(self._sessions) >= self._settings["max_sessions"]:
            issue = _issue("resource_limit", "every browser session slot is in use", retryable=True)
            return Health(state="degraded", issues=(issue,))
        return self._health

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        self._closed = True
        endings = [self._end(session, "closed") for session in list(self._sessions.values())]
        try:
            # Shielded: a shutdown cut off at its deadline leaves each ending running rather than canceling
            # it between detach and terminate.
            await asyncio.gather(*(asyncio.shield(ending) for ending in endings))
        finally:
            await self._engine.terminate_all()
        while self._tasks:
            await asyncio.gather(*list(self._tasks))
        self._remove_private_ca()
        return ProviderResult("completed", None)

    def profile_selection(self, requested: str | None) -> BrowserProfile:
        """The profile for a new session; raises ``ProfileNotAllowed`` for a request outside the allowed set."""
        return select_profile(
            allowed=list(self._settings["allowed_profiles"]),
            default=self._settings["default_profile"],
            selection=self._settings["profile_selection"],
            profiles=self._profiles,
            requested=requested,
        )

    # Sessions

    async def create_session(
        self, request: BrowserSessionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[BrowserSession]:
        refusal = self._refusal(request)
        if refusal is not None:
            return refusal
        session = _Session(secrets.token_hex(16), request.profile.profile_id, request.transient)
        self._sessions[session.handle] = session
        try:
            result = await self._open(session, request, context)
        except asyncio.CancelledError:
            await _wait_out(self._end(session, "closed"))
            raise
        except Exception as error:  # noqa: BLE001 - engine and controller failures are contained
            logger.warning("browser session creation failed (%s)", type(error).__name__)
            result = _failed("internal_error", f"the browser session could not be created ({type(error).__name__})")
        if result.outcome != "completed":
            await _wait_out(self._end(session, "closed"))
        return result

    async def close_session(self, session: str, context: ProviderExecutionContext) -> ProviderResult[BrowserSession]:
        final = self._final.get(session)
        if final is not None:
            return ProviderResult("completed", final)
        record = self._sessions.get(session)
        if record is None or not record.opened:
            return _failed("not_found", "no browser session has this handle")
        return ProviderResult("completed", await _wait_out(self._end(record, "closed")))

    async def navigate(self, request: Navigation, context: ProviderExecutionContext) -> ProviderResult[BrowserPage]:
        return await self._forward(
            request.session, lambda: self._controller.navigate(request, context), "the browser navigation"
        )

    async def observe(
        self, request: ObservationRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Observation]:
        return await self._forward(
            request.session, lambda: self._controller.observe(request, context), "the browser observation"
        )

    async def interact(
        self, request: InteractionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[InteractionResult]:
        return await self._forward(
            request.session, lambda: self._controller.interact(request, context), "the browser action"
        )

    async def screenshot(
        self, request: ScreenshotRequest, context: ProviderExecutionContext
    ) -> ProviderResult[Screenshot]:
        return await self._forward(
            request.session, lambda: self._controller.screenshot(request, context), "the browser screenshot"
        )

    async def _forward[T](
        self, session: str, call: Callable[[], Awaitable[ProviderResult[T]]], failure: str
    ) -> ProviderResult[T]:
        """Run ``call`` for an open session. An unknown, closed or still launching session is ``not_found``, one
        whose browser was lost ``interrupted``; a controller failure is contained as ``internal_error`` naming
        ``failure``, without its text."""
        record = self._sessions.get(session)
        if record is None:
            final = self._final.get(session)
            if final is not None and final.state == "interrupted":
                return _ended()
            return _failed("not_found", "no open browser session has this handle")
        if not record.opened:
            return _failed("not_found", "no open browser session has this handle")
        if record.ending is not None:
            return _ended()
        try:
            return await call()
        except Exception as error:  # noqa: BLE001 - controller failures are contained
            logger.warning("%s failed (%s)", failure, type(error).__name__)
            return _failed("internal_error", f"{failure} failed unexpectedly")

    def _refusal(self, request: BrowserSessionRequest) -> ProviderResult[BrowserSession] | None:
        if self._closed:
            return _failed("provider_unavailable", "the browser provider has been shut down")
        if self._health.state != "ready":
            return _failed("provider_unavailable", "the browser provider is not ready")
        profile = request.profile
        if (
            profile.profile_id not in self._settings["allowed_profiles"]
            or self._profiles.get(profile.profile_id) != profile
        ):
            return _failed("invalid_request", "the browser profile is not one of this provider's allowed profiles")
        if len(self._sessions) >= self._settings["max_sessions"]:
            return _failed("resource_limit", "every browser session slot is in use", retryable=True)
        return None

    async def _open(
        self, session: _Session, request: BrowserSessionRequest, context: ProviderExecutionContext
    ) -> ProviderResult[BrowserSession]:
        engine_handle = EngineHandle(session.handle)
        launch = EngineLaunch(self._settings["engine"], session.handle, request.profile)
        launched = await self._engine.launch(launch, context)
        if launched.outcome != "completed":
            return _unsuccessful(launched)
        if session.ending is None:
            attached = await self._controller.attach(engine_handle, request, context)
            if attached.outcome != "completed":
                return _unsuccessful(attached)
        if session.ending is not None:
            # Lost or shut down while starting: the context may have been created after the cleanup detached.
            await _quietly("detach", self._controller.detach(session.handle, None))
            return _failed("interrupted", "the browser session ended while it was being created", "interrupted")
        session.opened = True
        loop = asyncio.get_running_loop()
        session.backstop = loop.call_later(request.lifetime_ms / 1000, self._end, session, "expired")
        return ProviderResult("completed", BrowserSession(session.handle, "open", session.profile_id))

    def _lost(self, handle: str) -> None:
        """The engine's report that a handle's browser disconnected; it must not raise into the engine."""
        try:
            session = self._sessions.get(handle)
            if session is not None:
                self._end(session, "interrupted")
        except Exception as error:  # noqa: BLE001 - a callback failure must not reach the engine
            logger.warning("browser loss handling failed (%s)", type(error).__name__)

    def _end(self, session: _Session, state: FinalState) -> asyncio.Task[BrowserSession]:
        """Start ending ``session`` once; later calls return the same ending."""
        if session.ending is None:
            session.ending = self._track(self._teardown(session, state))
        return session.ending

    async def _teardown(self, session: _Session, state: FinalState) -> BrowserSession:
        if session.backstop is not None:
            session.backstop.cancel()
        final = BrowserSession(session.handle, state, session.profile_id)
        try:
            try:
                await _quietly("detach", self._controller.detach(session.handle, None))
            finally:
                await _quietly("terminate", self._engine.terminate(EngineHandle(session.handle), None))
        finally:
            del self._sessions[session.handle]
            if session.opened:
                self._final[session.handle] = final
                while len(self._final) > FINAL_STATES_KEPT:
                    self._final.popitem(last=False)
        return final

    def _track(self, coroutine: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # Private CA

    def _trust_private_ca(self) -> Health | None:
        """Make every worker trust the instance's private CA; ``None`` on success, else the unavailable health.

        The certificates are written to a file only this process can read, which each worker imports into its
        own trust store. The reference's text names the secret, never its contents.
        """
        if self._read_private_ca is None:
            return None
        try:
            pem = self._read_private_ca()
            self._remove_private_ca()  # an earlier initialization's copy
            self._ca_directory = temp_directories.make("grenslan-browser-ca")
            path = self._ca_directory / "private-ca.pem"
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="ascii") as file:
                file.write(pem)
            self._engine.trust((path,))
        except SecretUnavailable as error:
            return _unavailable(
                "provider_unavailable",
                f"the browser provider's private CA (/browser/private_ca_ref) could not be used: {error}",
            )
        except (OSError, UnicodeError) as error:
            logger.warning("browser private CA could not be installed (%s)", type(error).__name__)
            return _unavailable(
                "internal_error", "the browser provider's private CA (/browser/private_ca_ref) could not be installed"
            )
        return None

    def _remove_private_ca(self) -> None:
        if self._ca_directory is not None:
            temp_directories.remove(self._ca_directory)
            self._ca_directory = None

    # Probe

    async def _probe(self, context: LifecycleContext) -> Health:
        deadline = context.deadline_monotonic - PROBE_STOP_RESERVE_S
        if deadline <= time.monotonic():
            return _unavailable("timeout", "the lifecycle deadline leaves no time to start and stop the probe browser")
        handle = secrets.token_hex(16)
        default = self._profiles[self._settings["default_profile"]]
        step = "launch"
        try:
            started = time.monotonic()
            launched = await self._engine.launch_within(
                EngineLaunch(self._settings["engine"], handle, default), deadline, context.cancellation
            )
            if launched.outcome != "completed":
                return _unavailable(
                    launched.issues[0].code, f"the probe browser did not launch: {launched.issues[0].message}"
                )
            self.probe_startup_seconds = time.monotonic() - started
            step = "reading the engine version"
            version = self._engine.version(handle)
            # An identity is partly applied at launch, so the profiles are checked in one worker per distinct set of
            # launch settings: the default profile's worker for those launched like it, and one more for each other.
            groups: dict[object, list[BrowserProfile]] = {launch_key(default): []}
            for profile_id in self._settings["allowed_profiles"]:
                profile = self._profiles[profile_id]
                groups.setdefault(launch_key(profile), []).append(profile)
            rejected: list[str] = []
            for key, profiles in groups.items():
                if not profiles:
                    continue
                step = f"checking profile {profiles[0].profile_id}"
                if key == launch_key(default):
                    rejected.extend(await self._check_profiles(handle, profiles, version))
                    continue
                step = f"launching the browser for profile {profiles[0].profile_id}"
                rejected.extend(await self._check_in_own_worker(profiles, deadline, context))
            if rejected:
                return _unavailable(
                    "provider_unavailable", "the probe rejected browser profiles: " + "; ".join(rejected)
                )
            return Health(state="ready")
        except Exception as error:  # noqa: BLE001 - a probe failure leaves the provider unavailable
            logger.warning("browser probe failed at %s (%s)", step, type(error).__name__)
            return _unavailable("internal_error", f"the browser probe failed at {step} ({type(error).__name__})")
        finally:
            self._track(_quietly("stop the probe browser", self._engine.terminate(EngineHandle(handle), None)))

    async def _check_profiles(self, handle: str, profiles: list[BrowserProfile], version: str) -> list[str]:
        """Each of ``profiles`` that the worker ``handle`` does not present consistently, with the reason."""
        rejected = []
        for profile in profiles:
            problem = await self._profile_problem(handle, profile, version)
            if problem is not None:
                rejected.append(f"{profile.profile_id}: {problem}")
        return rejected

    async def _check_in_own_worker(
        self, profiles: list[BrowserProfile], deadline: float, context: LifecycleContext
    ) -> list[str]:
        """Check ``profiles``, which share launch switches, in a worker launched with them, and stop that worker."""
        handle = secrets.token_hex(16)
        try:
            launched = await self._engine.launch_within(
                EngineLaunch(self._settings["engine"], handle, profiles[0]), deadline, context.cancellation
            )
            if launched.outcome != "completed":
                return [
                    f"{profile.profile_id}: its browser did not launch ({launched.issues[0].message})"
                    for profile in profiles
                ]
            return await self._check_profiles(handle, profiles, self._engine.version(handle))
        finally:
            await _quietly("stop a probe browser", self._engine.terminate(EngineHandle(handle), None))

    async def _profile_problem(self, handle: str, profile: BrowserProfile, version: str) -> str | None:
        if profile.user_agent is not None and not is_desktop(profile):
            problem = user_agent_problem(profile.user_agent, version)
            if problem is not None:
                return problem
        request = BrowserSessionRequest(profile, int(self._settings["session_lifetime_ms"]), transient=True)
        attached = await self._controller.attach(EngineHandle(handle), request, None)
        if attached.outcome != "completed":
            return f"no browser context could be created ({attached.issues[0].message})"
        try:
            observed = await self._controller.identity(handle)
        finally:
            await self._controller.detach(handle, None)
        if profile.persona is not None:
            return persona_identity_problem(profile, observed, version)
        if is_desktop(profile):
            return desktop_identity_problem(profile, observed, version)
        if profile.user_agent is None:
            problem = user_agent_problem(observed.user_agent, version)
            if problem is not None:
                return f"the engine's own user agent is unusable: {problem}"
        return identity_problem(profile.user_agent or observed.user_agent, observed)


def _plain(value: Any) -> Any:
    """``value`` with every mapping a dict and every sequence but a string a list, to send as JSON."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, frozenset, set)):
        return [_plain(item) for item in value]
    return value


def create(instance: InstanceSettings) -> BrowserProvider:
    if instance.secret is not None or "credential_ref" in instance.settings:
        raise ConfigurationProblem("/credential_ref", "the browser provider does not send credentials")
    if "endpoint" in instance.settings:
        raise ConfigurationProblem("/endpoint", "the browser provider has no endpoint")
    if instance.network_scope is None:
        raise ConfigurationProblem("/network_scope", "a network scope admitting the pages to browse is required")
    settings = instance.settings["browser"]
    engine_class = _ENGINES.get(settings["engine"])
    if engine_class is None:
        raise ConfigurationProblem("/browser/engine", "unknown browser engine")
    engines = _CONTROLLERS.get(settings["controller"])
    if engines is None:
        raise ConfigurationProblem("/browser/controller", "unknown browser controller")
    if settings["engine"] not in engines:
        raise ConfigurationProblem("/browser/controller", "the controller cannot drive the configured engine")
    try:
        from grenslan.browser.worker import WorkerSettings
    except ImportError:
        raise ConfigurationProblem(
            "/implementation", "the browser provider needs the optional 'browser' extra, which is not installed"
        ) from None
    profiles = {
        name: profile_from_config(name, instance.browser_profiles[name]) for name in settings["allowed_profiles"]
    }
    adapter = instance.settings.get("adapter_settings", {})
    personas = bool(adapter.get("personas", False))
    if personas and "executable_path" not in adapter:
        raise ConfigurationProblem("/adapter_settings/personas", "personas need a configured executable_path")
    if "interact" in adapter and "executable_path" not in adapter:
        raise ConfigurationProblem("/adapter_settings/interact", "interact applies to a configured executable_path")
    for index, name in enumerate(settings["allowed_profiles"]):
        if profiles[name].persona is not None and not personas:
            raise ConfigurationProblem(
                f"/browser/allowed_profiles/{index}", "a persona profile needs a browser that declares persona support"
            )
    executable = None
    if "executable_path" in adapter:
        executable = PinnedExecutable.open(Path(adapter["executable_path"]), adapter["executable_sha256"])
    startup_timeout_s = int(adapter.get("startup_timeout_ms", DEFAULT_STARTUP_TIMEOUT_MS)) / 1000
    # The probe starts one worker for the default profile's launch settings and one for each other set. The first
    # desktop profile needs one more, started only to read the browser's version and its own identity.
    probe_workers = len({launch_key(profile) for profile in profiles.values()})
    if any(is_desktop(profile) for profile in profiles.values()):
        probe_workers += 1
    worker_settings = WorkerSettings(
        trust_anchors=(),
        startup_timeout_s=startup_timeout_s,
        local_data_bytes=int(instance.limits["max_temp_bytes"]),
        max_bytes=int(settings.get("max_action_bytes", DEFAULT_MAX_ACTION_BYTES)),
        executable=None if executable is None else executable.path,
    )
    policy = NetworkPolicy.from_scope(instance.network_scope, retrieval=True)
    engine = engine_class(worker_settings, policy, resolver=instance.resolver, executable=executable)
    # The controller runs in each worker's controller host (AD-437); these are the settings it is built from there.
    controller = RemoteController(
        engine,
        {
            "network_scope": _plain(instance.network_scope),
            "retrieval": True,
            "navigation_timeout_s": worker_settings.navigation_timeout_s,
            "screenshot_max": list(worker_settings.screenshot_max),
            "max_screenshot_pixels": int(settings["max_screenshot_pixels"]),
            "max_downloads_per_action": int(settings.get("max_downloads_per_action", DEFAULT_MAX_DOWNLOADS_PER_ACTION)),
            "max_action_bytes": worker_settings.max_bytes,
            "background_write_hosts": sorted(settings.get("background_write_hosts", ())),
        },
    )
    return BrowserProvider(
        settings=settings,
        profiles=profiles,
        engine=engine,
        controller=controller,
        private_ca=instance.private_ca,
        interact=bool(adapter.get("interact", True)),
        startup_allowance=startup_timeout_s * probe_workers + PROBE_STOP_RESERVE_S + PROBE_CHECK_MARGIN_S,
    )


def implementation() -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="browser",
        factory=create,
        manifest=MANIFEST,
        settings_schema=SETTINGS_SCHEMA,
    )
