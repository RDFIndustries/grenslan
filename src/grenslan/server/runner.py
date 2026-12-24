"""Validate the configuration, start providers, and serve HTTPS until stopped (SERVICE-CONFIGURATION.md D6 to D8).

Everything is validated before the port is bound: both configuration files
with their environment overrides, the TLS pair, the issuers' key sets and every
provider's declaration. Any failure there stops startup. A provider that fails
to initialize does not stop startup; it is ``unavailable``.

The service runs as one process with one event loop. ``SIGHUP`` reloads
credentials and issuers on that loop, so revocation can cancel request work.
``SIGTERM`` drains before the listener closes (EXECUTION-DESIGN.md E7): new
work is refused, running work is interrupted and answered, and only then is
the server told to exit.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import signal
import ssl
import time
from collections.abc import Callable, Coroutine, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any, get_args

import uvicorn

from grenslan.config.loader import ConfigLoadError, LoadProblem, load_provider_config_file, version_problem
from grenslan.config.provider_config import ProviderConfig
from grenslan.config.retrieval_settings import retrieval_settings
from grenslan.config.secrets import SecretStore, SecretUnavailable
from grenslan.config.service_config import (
    PROVIDER_CONFIG_VARIABLE,
    SERVICE_CONFIG_VARIABLE,
    ExecutionSettings,
    ServiceConfig,
    execution_problems,
    load_service_config_file,
    resolver_settings,
    secret_store,
)
from grenslan.contracts.registry import ToolRegistry
from grenslan.extraction.protocol import FORMATS as TEXT_FORMATS
from grenslan.network.resolver import build_resolver, read_hosts
from grenslan.network.resolver_settings import ResolverSettings
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.contract import Format
from grenslan.providers.registry import ImplementationRegistry
from grenslan.providers.runtime import ProviderSet
from grenslan.retrieval.holds import origin_holds
from grenslan.search.image_search import ImageSearchHandler
from grenslan.search.tracker_rules import RuleSet, TrackerCleaner
from grenslan.search.web_search import WebSearchHandler
from grenslan.server.app import create_app
from grenslan.server.authenticator import Authenticator
from grenslan.server.deployment import (
    AccessReloader,
    argument_limits,
    build_authenticator,
    exposure_profile,
    ingress_settings,
    load_issuers,
    load_tracker_rules,
    security_log,
)
from grenslan.server.health import provider_health
from grenslan.server.tls import server_ssl_context
from grenslan.service.admission import Admission
from grenslan.service.artifact_tools import ArtifactGetHandler, ArtifactReleaseHandler, artifacts_note, release_note
from grenslan.service.artifacts import ARTIFACT_TOOL, ArtifactSettings, ArtifactStore
from grenslan.service.browser_sessions import BrowserSessionStore, browser_limits, session_limits_note
from grenslan.service.browser_tools import (
    BrowserInteractHandler,
    BrowserNavigateHandler,
    BrowserObserveHandler,
    BrowserScreenshotHandler,
    BrowserSessionCloseHandler,
    BrowserSessionCreateHandler,
    interaction_note,
    navigation_note,
    observation_note,
    screenshot_note,
)
from grenslan.service.budget import ByteBudget
from grenslan.service.capabilities import CapabilitiesHandler, public_limits
from grenslan.service.citations import CitationIndex
from grenslan.service.context import InvocationContext
from grenslan.service.continuations import ContinuationStore
from grenslan.service.dispatch import ToolDispatcher, ToolHandler
from grenslan.service.document_tools import (
    DocumentFindHandler,
    DocumentInspectHandler,
    DocumentMediaHandler,
    DocumentOpenHandler,
    DocumentReadHandler,
    DocumentRenderHandler,
    DocumentTablesHandler,
)
from grenslan.service.evidence_tools import (
    INTEGRITY_LIMITATION,
    OBSERVATION_LIMITATION,
    CitationGetHandler,
    SourceVerifyHandler,
)
from grenslan.service.image_tools import (
    IMAGE_FORMATS,
    IMAGE_TOOLS,
    ImageInspectHandler,
    ImageOcrHandler,
    ImageOpenHandler,
    ImageTransformHandler,
)
from grenslan.service.intelligence import Interpreter
from grenslan.service.operation_tools import OperationCancelHandler, OperationResultsHandler, OperationStatusHandler
from grenslan.service.operations import OperationStore
from grenslan.service.profiles import AUTHENTICATE_PERMISSION, UPLOAD_PERMISSION
from grenslan.service.quotation_tool import QuotationVerifyHandler
from grenslan.service.quotations import LIMITATION as QUOTATION_LIMITATION
from grenslan.service.representations import Derivations
from grenslan.service.retrieval_cache import build_retrieval_cache
from grenslan.service.uploads import Uploads, UploadSettings
from grenslan.service.web_inspect import (
    Inspection,
    WebFindHandler,
    WebLinksHandler,
    WebReadHandler,
    inspection_note,
)
from grenslan.service.web_open import WebOpenHandler
from grenslan.service.web_traverse import WebTraverseHandler

DEFAULT_SERVICE_CONFIG = Path("/etc/grenslan/service.yaml")
_PROBE_SECONDS = 30.0
"""How long the upload detection worker's confinement probe may take at startup."""
DEFAULT_PROVIDER_CONFIG = Path("/etc/grenslan/providers.yaml")
# Every implemented tool and the provider capabilities it needs; capabilities_get reports from this.
TOOL_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "capabilities_get": (),
    "web_search": ("search.query",),
    "image_search": ("search.query#images",),
    "web_open": ("retrieval.http",),
    "web_traverse": ("retrieval.http",),
    "web_read": ("content.read",),
    "web_find": ("content.read",),
    "web_links": ("content.read",),
    "operation_status": (),
    "operation_results": (),
    "operation_cancel": (),
    "browser_session_create": ("browser.session",),
    "browser_session_close": ("browser.session",),
    "browser_navigate": ("browser.navigate",),
    "browser_observe": ("browser.observe",),
    "browser_interact": ("browser.interact",),
    "browser_screenshot": ("browser.screenshot",),
    "artifact_get": (),
    "artifact_release": (),
    "document_open": ("content.inspect",),
    "document_inspect": ("content.inspect",),
    "document_read": ("content.read",),
    "document_find": ("content.find",),
    "document_tables": ("content.tables",),
    "document_render": ("content.render",),
    "document_media": ("content.media",),
    "image_open": ("content.inspect",),
    "image_inspect": ("content.inspect",),
    "image_transform": ("content.transform",),
    "image_ocr": ("content.inspect", "ocr.recognize"),
    "citation_get": (),
    "quotation_verify": ("content.find",),
    "source_verify": (),
}
# The tools that process only some formats: an instance serves one only for those formats.
TOOL_FORMATS: dict[str, frozenset[str]] = {
    **dict.fromkeys(("image_open", *IMAGE_TOOLS), frozenset(IMAGE_FORMATS)),
    "document_read": frozenset(get_args(Format)) - frozenset(IMAGE_FORMATS),
    # The web tools read whole text formats only; a page or image reader does not serve them.
    **dict.fromkeys(("web_read", "web_find", "web_links"), frozenset(TEXT_FORMATS)),
}
CITATION_TOOL = "citation_get"
GENERATED_NOTE = (
    "Generated output is a model's reading of the source, attributed to its provider and model; "
    "it is not source content."
)


GENERATING_TOOLS = ("document_read", "image_inspect", "image_ocr")


def generated_notes(interpreter: Any) -> dict[str, Callable[[], str]]:
    """What the tools that may send content to a model say of the output a model generates: nothing unless optional
    intelligence is on, as ``interpreter`` (an ``Interpreter``, or None without one) reports at each call."""

    def note() -> str:
        return GENERATED_NOTE if interpreter is not None and interpreter.enabled else ""

    return dict.fromkeys(GENERATING_TOOLS, note)


# Service-level statements added to an enabled tool's limitations.
TOOL_NOTES: dict[str, Callable[[], str]] = {
    "quotation_verify": lambda: QUOTATION_LIMITATION,
    "source_verify": lambda: f"{INTEGRITY_LIMITATION} {OBSERVATION_LIMITATION}",
}
ASYNC_TOOLS = frozenset({
    "web_search", "image_search", "web_open", "web_read", "web_find", "web_links",
    "document_open", "document_inspect", "document_read", "document_find", "document_tables", "document_render",
    "document_media", "image_open", "image_inspect", "image_transform", "image_ocr", "quotation_verify",
    "source_verify",
})  # fmt: skip
# Synchronous tools that still take an admission slot, a deadline and drain tracking.
ADMITTED_SYNC_TOOLS = frozenset({
    "browser_session_create", "browser_session_close", "browser_navigate", "browser_observe", "browser_interact",
    "browser_screenshot", "artifact_get", "artifact_release", "web_traverse", "citation_get",
})  # fmt: skip


class GrantedPermissions:
    """A tool is permitted when the authenticated grant lists it."""

    def permits(self, context: InvocationContext, tool: str) -> bool:
        return tool in context.permissions


@dataclass(frozen=True)
class ConfigPaths:
    service: Path
    providers: Path

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> ConfigPaths:
        return cls(
            service=Path(environ.get(SERVICE_CONFIG_VARIABLE, DEFAULT_SERVICE_CONFIG)),
            providers=Path(environ.get(PROVIDER_CONFIG_VARIABLE, DEFAULT_PROVIDER_CONFIG)),
        )


@dataclass(frozen=True)
class ValidatedConfiguration:
    service: ServiceConfig
    providers: ProviderConfig
    authenticator: Authenticator
    tls: ssl.SSLContext
    tracker_rules: RuleSet
    resolver: ResolverSettings | None


def search_retriever(providers: ProviderSet, web_open: WebOpenHandler) -> WebOpenHandler | None:
    """What ``web_search`` reads its results with: ``web_open`` when direct HTTP retrieval is declared (TC-013).

    A declared provider that is not serving yet answers each page ``provider_unavailable`` until it is, as
    ``capabilities_get`` reports ``web_search.retrieve`` for any declared provider.
    """
    return web_open if providers.declaring("retrieval", "retrieval.http") else None


def validate_configuration(
    paths: ConfigPaths, environ: Mapping[str, str], tools: ToolRegistry, implementations: ImplementationRegistry
) -> ValidatedConfiguration:
    """Everything ``check-config`` checks. Raises ``ConfigLoadError`` or ``TlsConfigError``.

    Each problem location is prefixed with the file it was found in.
    """
    versions = [problem for path in (paths.service, paths.providers) if (problem := version_problem(path))]
    if versions:
        raise ConfigLoadError(versions)
    with _located(paths.service):
        service = load_service_config_file(paths.service, environ, tool_names=frozenset(tools.tool_names))
        authenticator = build_authenticator(service, load_issuers(service))
        tracker_rules = load_tracker_rules(service)
        resolver = resolver_settings(service)
        if resolver is not None:
            problems = resolver_problems(resolver, secret_store(service))
            if problems:
                raise ConfigLoadError(problems)
    tls_files = service.data["tls"]
    tls = server_ssl_context(Path(tls_files["certificate_file"]), Path(tls_files["private_key_file"]))
    with _located(paths.providers):
        providers = load_provider_config_file(paths.providers, implementations.specs())
        problems = private_ca_problems(providers, secret_store(service))
        if problems:
            raise ConfigLoadError(problems)
    crossed = execution_problems(ExecutionSettings.from_config(service), provider_limits=providers.data["limits"])
    if crossed:
        raise ConfigLoadError([LoadProblem(f"{paths.service}: {p.location}", p.message) for p in crossed])
    return ValidatedConfiguration(service, providers, authenticator, tls, tracker_rules, resolver)


def resolver_problems(settings: ResolverSettings, secrets: SecretStore) -> list[LoadProblem]:
    """Problems with the files the resolver reads at startup: private CA bundles and the hosts file."""
    problems: list[LoadProblem] = []
    servers = [("/resolver/default", settings.default)] if settings.default is not None else []
    servers += [(f"/resolver/routes/{index}", route.server) for index, route in enumerate(settings.routes)]
    for base, server in servers:
        if server is not None and server.ca_ref is not None:
            try:
                secrets.ca_bundle(server.ca_ref)
            except SecretUnavailable as error:
                problems.append(LoadProblem(f"{base}/ca_ref", str(error)))
    try:
        read_hosts(settings.hosts_file)
    except ValueError as error:
        problems.append(LoadProblem("/resolver/hosts_file", str(error)))
    return problems


def private_ca_problems(providers: ProviderConfig, secrets: SecretStore) -> list[LoadProblem]:
    """Enabled providers whose private CA reference cannot be read or holds no CA certificate (PC-019, PC-036)."""
    problems: list[LoadProblem] = []
    for provider_id, settings in providers.providers.items():
        if not settings["enabled"]:
            continue
        for section in ("endpoint", "browser", "adapter_settings"):
            reference = settings.get(section, {}).get("private_ca_ref")
            if reference is None:
                continue
            try:
                secrets.ca_bundle(str(reference))
            except SecretUnavailable as error:
                problems.append(LoadProblem(f"/providers/{provider_id}/{section}/private_ca_ref", str(error)))
    return problems


@contextlib.contextmanager
def _located(path: Path) -> Iterator[None]:
    try:
        yield
    except ConfigLoadError as exc:
        raise ConfigLoadError([LoadProblem(f"{path}: {p.location}", p.message) for p in exc.problems]) from None


async def run_service(
    environ: Mapping[str, str] | None = None,
    *,
    implementations: ImplementationRegistry | None = None,
    started: Callable[[uvicorn.Server], None] | None = None,
    on_artifacts: Callable[[ArtifactStore], None] | None = None,
) -> None:
    """Run until the server is told to exit; ``started`` receives the server once it is listening.

    ``on_artifacts`` receives the artifact store once it exists, before the
    service starts serving, so an embedding application can publish into it.
    """
    environ = dict(os.environ if environ is None else environ)
    implementations = builtin_registry() if implementations is None else implementations
    paths = ConfigPaths.from_environment(environ)
    tools = ToolRegistry.load()
    validated = validate_configuration(paths, environ, tools, implementations)
    service = validated.service
    # The resolver outlives the providers, which use it until they have stopped.
    async with build_resolver(validated.resolver, secret_store(service)) as resolver:
        providers = await ProviderSet.start(
            validated.providers, implementations, secret_store(service), resolver=resolver
        )
        sessions: BrowserSessionStore | None = None
        artifacts: ArtifactStore | None = None
        execution: ExecutionSettings | None = None
        try:
            profile = exposure_profile(service)
            execution = ExecutionSettings.from_config(service)
            cleaner = TrackerCleaner(validated.tracker_rules)
            policy = GrantedPermissions()
            # Artifacts and search results have separate byte budgets, so neither can take the other's space.
            artifact_settings = ArtifactSettings.from_cache(validated.providers.data["cache"])
            artifact_budget = ByteBudget(artifact_settings.max_bytes)
            search_budget = ByteBudget(int(validated.providers.data["cache"]["max_bytes"]))
            artifacts = ArtifactStore(
                artifact_budget,
                artifact_settings,
                fetchable=lambda c: policy.permits(c, ARTIFACT_TOOL) and ARTIFACT_TOOL in profile,
                reach=validated.authenticator,
            )
            if on_artifacts is not None:
                on_artifacts(artifacts)
            uploads = Uploads(artifacts, UploadSettings.from_service(service.data))
            await uploads.initialize(time.monotonic() + _PROBE_SECONDS)
            session_limits = browser_limits(validated.providers)
            sessions = BrowserSessionStore(
                providers,
                session_limits,
                reach=validated.authenticator,
                artifacts=artifacts,
                may_authenticate=lambda c: (
                    policy.permits(c, AUTHENTICATE_PERMISSION) and AUTHENTICATE_PERMISSION in profile
                ),
            )
            session_note = session_limits_note(providers, session_limits)
            artifact_note = artifacts_note(artifact_settings, artifact_budget)
            interpreter = Interpreter(providers, validated.providers, profile=profile)
            capabilities = CapabilitiesHandler(
                registry=tools,
                providers=providers,
                requirements=TOOL_REQUIREMENTS,
                profile_name=service.data["tools"]["profile"],
                profile=profile,
                limits=public_limits(validated.providers),
                notes={
                    "web_search": cleaner.statement,
                    "image_search": cleaner.statement,
                    "browser_session_create": session_note,
                    "browser_session_close": session_note,
                    "browser_navigate": navigation_note,
                    "browser_observe": observation_note,
                    "browser_interact": interaction_note,
                    "browser_screenshot": screenshot_note,
                    "artifact_get": artifact_note,
                    "artifact_release": release_note,
                    "web_read": inspection_note("web_read"),
                    "web_find": inspection_note("web_find"),
                    "web_links": inspection_note("web_links"),
                    **TOOL_NOTES,
                    **generated_notes(interpreter),
                },
                formats=TOOL_FORMATS,
                asynchronous=ASYNC_TOOLS,
                retrieval=retrieval_settings(validated.providers),
                upload_problem=lambda: uploads.problem,
                interpreter=interpreter,
            )
            search_settings = {
                "providers": providers,
                "limits": validated.providers.data["limits"],
                "cache": validated.providers.data["cache"],
                "cleaner": cleaner,
                "budget": search_budget,
            }
            image_search = ImageSearchHandler(**search_settings)
            limits = validated.providers.data["limits"]
            admission = Admission(
                max_concurrent=int(limits["max_concurrency"]),
                max_per_application=execution.max_concurrent_per_application,
                max_waiting=execution.max_waiting,
                reserved_light=execution.light_reserve(int(limits["max_concurrency"])),
            )
            operations = OperationStore(
                execution,
                admission,
                policy=policy,
                work_timeout_seconds=int(limits["timeout_ms"]) / 1000,
                max_output_bytes=int(limits["max_output_bytes"]),
                reach=validated.authenticator,
            )
            # One derivation store for the inspection tools and web_open, so each derives an original once.
            derivations = Derivations(artifacts, providers)
            web_open = WebOpenHandler(
                providers=providers,
                sessions=sessions,
                artifacts=artifacts,
                config=validated.providers,
                profile=profile,
                holds=origin_holds(retrieval_settings(validated.providers)),
                cache=build_retrieval_cache(validated.providers, artifacts),
                derivations=derivations,
            )
            continuations = ContinuationStore(
                lifetime_seconds=int(validated.providers.data["cache"]["cursor_lifetime_ms"]) / 1000
            )
            citations = CitationIndex(artifacts)
            inspection = Inspection(
                artifacts,
                derivations,
                continuations,
                providers,
                limits,
                citations=citations,
                cites=lambda c: policy.permits(c, CITATION_TOOL) and CITATION_TOOL in profile,
            )
            web_search = WebSearchHandler(**search_settings, retriever=search_retriever(providers, web_open))
            image_ocr = ImageOcrHandler(inspection, derivations, uploads, continuations, interpreter=interpreter)
            handlers: dict[str, ToolHandler] = {
                "capabilities_get": capabilities,
                "web_search": web_search,
                "image_search": image_search,
                "web_open": web_open,
                "web_traverse": WebTraverseHandler(web_open),
                "web_read": WebReadHandler(inspection),
                "web_find": WebFindHandler(inspection),
                "web_links": WebLinksHandler(inspection),
                "operation_status": OperationStatusHandler(operations),
                "operation_results": OperationResultsHandler(operations),
                "operation_cancel": OperationCancelHandler(operations),
                "browser_session_create": BrowserSessionCreateHandler(sessions, providers, validated.providers),
                "browser_session_close": BrowserSessionCloseHandler(sessions),
                "browser_navigate": BrowserNavigateHandler(sessions, validated.providers),
                "browser_observe": BrowserObserveHandler(sessions, limits),
                "browser_interact": BrowserInteractHandler(sessions, validated.providers),
                "browser_screenshot": BrowserScreenshotHandler(sessions, artifacts, limits),
                "artifact_get": ArtifactGetHandler(artifacts, limits),
                "artifact_release": ArtifactReleaseHandler(artifacts),
                "document_open": DocumentOpenHandler(inspection, derivations, uploads, providers, web_open=web_open),
                "document_inspect": DocumentInspectHandler(inspection, derivations, uploads),
                "document_read": DocumentReadHandler(inspection, derivations, uploads, interpreter=interpreter),
                "document_find": DocumentFindHandler(inspection, derivations, uploads),
                "document_tables": DocumentTablesHandler(inspection, derivations, uploads),
                "document_render": DocumentRenderHandler(inspection, derivations, uploads),
                "document_media": DocumentMediaHandler(inspection, derivations, uploads),
                "image_open": ImageOpenHandler(inspection, derivations, uploads, web_open=web_open),
                "image_inspect": ImageInspectHandler(inspection, derivations, uploads, interpreter=interpreter),
                "image_transform": ImageTransformHandler(inspection, derivations, uploads),
                "image_ocr": image_ocr,
                "quotation_verify": QuotationVerifyHandler(inspection, derivations, uploads, image_ocr),
                CITATION_TOOL: CitationGetHandler(inspection, derivations, citations),
                "source_verify": SourceVerifyHandler(inspection, web_open, derivations),
            }
            if set(handlers) != set(TOOL_REQUIREMENTS):
                raise RuntimeError("every implemented tool must declare its provider requirements")
            dispatcher = ToolDispatcher(
                tools,
                handlers=handlers,
                policy=policy,
                profile=profile,
                max_request_bytes=service.data["ingress"]["max_request_bytes"],
                argument_limits=argument_limits(service),
                cancel_grace_seconds=execution.cancel_grace_ms / 1000,
                admission=admission,
                max_wait_seconds=execution.max_wait_ms / 1000,
                operations=operations,
                work_timeout_seconds=int(limits["timeout_ms"]) / 1000,
                admitted_sync=ADMITTED_SYNC_TOOLS,
                served=capabilities.advertised,
            )
            app = create_app(
                registry=tools,
                dispatcher=dispatcher,
                authenticator=validated.authenticator,
                settings=ingress_settings(service),
                security=security_log(service),
                operations=operations,
                artifacts=artifacts,
                transfer_stall_seconds=int(limits["timeout_ms"]) / 1000,
                mcp_read_bytes=int(limits["max_output_bytes"]),
                mcp_read_deadline_seconds=int(limits["timeout_ms"]) / 1000,
                sessions=sessions,
                uploads=uploads,
                may_upload=lambda c: policy.permits(c, UPLOAD_PERMISSION) and UPLOAD_PERMISSION in profile,
                health=provider_health(providers),
            )
            loop = asyncio.get_running_loop()
            server = _DrainingServer(
                _uvicorn_config(app, service, validated.tls, execution),
                loop,
                drain=lambda: dispatcher.drain(execution.shutdown_grace_ms / 1000),
            )
            reloader = AccessReloader(
                paths.service, environ, frozenset(tools.tool_names), service, validated.authenticator, cleaner
            )
            loop.add_signal_handler(signal.SIGHUP, reloader.reload)
            checks = validated.providers.health_checks()
            checking = None if checks is None else asyncio.create_task(providers.keep_checking(*checks))
            try:
                serving = asyncio.create_task(server.serve())
                while not server.started and not serving.done():
                    await asyncio.sleep(0.01)
                if server.started and started is not None:
                    started(server)
                await serving
            finally:
                loop.remove_signal_handler(signal.SIGHUP)
                # The provider checks end, with any lifecycle call they are making, before anything is shut down.
                if checking is not None:
                    checking.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await checking
        finally:
            # Artifacts go first, after their open reads drain; then open browser sessions are
            # closed while their providers can still close them.
            try:
                if artifacts is not None:
                    drain = 0.0 if execution is None else execution.shutdown_grace_ms / 1000
                    await artifacts.shutdown(drain_seconds=drain)
            finally:
                try:
                    if sessions is not None:
                        await sessions.shutdown()
                finally:
                    await providers.shutdown()


class _DrainingServer(uvicorn.Server):
    """A uvicorn server whose ``SIGTERM`` drains the service's work before uvicorn's own shutdown begins.

    uvicorn installs its handlers with ``signal.signal`` while it serves, so a
    loop signal handler would be replaced; the drain is hooked in here instead.
    Other signals keep uvicorn's behavior. A ``SIGTERM`` that arrives while a
    drain is already under way changes nothing: the drain is bounded.
    """

    def __init__(
        self,
        config: uvicorn.Config,
        loop: asyncio.AbstractEventLoop,
        *,
        drain: Callable[[], Coroutine[Any, Any, bool]],
    ) -> None:
        super().__init__(config)
        self._loop = loop
        self._drain = drain
        self._draining: asyncio.Task[None] | None = None
        self._drain_begun = False

    @property
    def draining(self) -> bool:
        """Whether the drain has begun: admission is closed and running work has been told to stop."""
        return self._drain_begun

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        if sig != signal.SIGTERM:
            super().handle_exit(sig, frame)
            return
        if self._draining is None and not self.should_exit:
            self._loop.call_soon_threadsafe(self._start_drain)

    def _start_drain(self) -> None:
        if self._draining is None:
            self._draining = self._loop.create_task(self._drain_then_exit())

    async def _drain_then_exit(self) -> None:
        try:
            drain = self._drain()
            # The drain closes admission and signals running work before its first suspension, so by the time
            # another task can observe this flag, both have happened.
            self._drain_begun = True
            await drain
        finally:
            self.should_exit = True


def _uvicorn_config(
    app: Any, service: ServiceConfig, tls: ssl.SSLContext, execution: ExecutionSettings
) -> uvicorn.Config:
    listen = service.data["listen"]
    return uvicorn.Config(
        app,
        host=listen["host"],
        port=listen["port"],
        ssl_context_factory=lambda _config, _default: tls,
        lifespan="on",
        # No reverse proxy is part of the design, so forwarded headers are never trusted.
        proxy_headers=False,
        server_header=False,
        log_config=None,
        # Responses still being written when the drain ends get this long before their connections are cut.
        timeout_graceful_shutdown=math.ceil(execution.cancel_grace_ms / 1000),
    )
