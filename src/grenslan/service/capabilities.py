"""``capabilities_get``: the effective capabilities available to the caller (TC-042, TC-043, PC-010, PC-064).

Each public tool the caller can see (in the service profile and in the
caller's permissions) is reported with one status:

- ``unsupported``: this service does not implement the tool;
- ``enabled``: implemented, and every provider capability it needs is served
  by at least one ``ready`` or ``degraded`` instance;
- ``unavailable``: an enabled instance declares the capability, but none is
  currently serving it;
- ``disabled``: no enabled instance declares it.

A requirement may name a category as ``capability#category`` (``search.query#images``
for ``image_search``); only instances that declare that category for the
capability then count.

When ``browser_interact`` is visible, the caller also gets the capability
``browser.authenticate`` (TC-059): ``enabled`` when it holds the
``browser_authenticate`` permission and the profile allows it, otherwise
``disabled``. It can also be requested by that name.

When ``web_open`` is visible, the caller also gets ``browser.render`` (the
``browser_render`` permission, allowed by the profile), ``browser.challenge``
(the ``browser_challenge`` permission, allowed by the profile, and an operator
challenge policy other than ``refuse``) and ``web_open.auto_render`` (the
operator allows automatic rendering and ``browser.render`` is enabled). Each is
``enabled`` or ``disabled`` and can also be requested by name. It also gets
``web_open.cache``, ``enabled`` when the operator keeps a retrieval cache
(``retrieval.cache_max_entries`` above 0) and ``web_open`` is advertised.

When ``web_search`` is visible, the caller also gets ``web_search.retrieve``:
``enabled`` when it can also use ``web_open``, ``disabled`` when it cannot, and
``unavailable`` when the deployment does not retrieve over HTTP.

When the deployment accepts uploads and ``artifact_get`` is visible, without
which an upload could never be read, the caller also gets ``upload`` (TC-024):
``enabled`` when it holds the ``upload`` permission and the profile allows it,
``unavailable`` when it does but the confined worker that detects uploaded
formats cannot run on this host, and ``disabled`` otherwise. It can also be
requested by that name.

When ``document_read``, ``image_inspect`` or ``image_ocr`` is visible, the
caller also gets ``intelligence`` (TC-057): ``enabled`` when it holds the
``intelligence`` permission and the profile allows it, otherwise ``disabled``.
It can also be requested by that name.

When ``source_verify`` is visible, the caller also gets its modes:
``source_verify.fresh`` and ``source_verify.compare``, reported as
``web_search.retrieve`` is (they acquire as ``web_open`` does), and
``source_verify.integrity``, ``enabled`` when it can use ``artifact_get`` and
otherwise ``disabled``. When ``quotation_verify`` is visible, it also gets
``quotation_verify.normalized``, ``enabled``. Each can also be requested by
name.

Tools the caller cannot see are omitted. Requested by name, they are reported
as ``disabled`` with no further detail, so the response reveals no more than
an invocation would; unknown names are ``unsupported``. Provider instance and
implementation identities, endpoints and health details are never reported,
because they describe private topology.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, get_args

from grenslan import __version__
from grenslan.config.provider_config import ProviderConfig
from grenslan.config.retrieval_settings import RetrievalSettings, retrieval_settings
from grenslan.contracts.envelope import Issue, Status
from grenslan.contracts.registry import ToolRegistry
from grenslan.providers.contract import Format
from grenslan.providers.registry import capability_family
from grenslan.providers.runtime import ProviderSet
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.intelligence import Interpreter
from grenslan.service.profiles import (
    AUTHENTICATE_PERMISSION,
    CHALLENGE_PERMISSION,
    INTELLIGENCE_PERMISSION,
    RENDER_PERMISSION,
    UPLOAD_PERMISSION,
)

AUTHENTICATE_CAPABILITY = "browser.authenticate"
RENDER_CAPABILITY = "browser.render"
CHALLENGE_CAPABILITY = "browser.challenge"
UPLOAD_CAPABILITY = "upload"
INTELLIGENCE_CAPABILITY = "intelligence"
_INTELLIGENCE_TOOLS = ("document_read", "image_inspect", "image_ocr")
_INTERPRETATION = ("document_interpretation", "vision", "summarization", "translation")
# What each tool may send to a model, and the model capabilities that serve it.
_MODEL_CAPABILITIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "document_read.interpretation": ("document_read", _INTERPRETATION),
    "image_inspect.interpretation": ("image_inspect", _INTERPRETATION[:3]),
    "document_read.model_assisted_ocr": ("document_read", ("model_ocr",)),
    "image_ocr.model_assisted": ("image_ocr", ("model_ocr",)),
}
AUTO_RENDER_CAPABILITY = "web_open.auto_render"
CACHE_CAPABILITY = "web_open.cache"
RETRIEVE_CAPABILITY = "web_search.retrieve"
FRESH_CAPABILITY = "source_verify.fresh"
COMPARE_CAPABILITY = "source_verify.compare"
INTEGRITY_CAPABILITY = "source_verify.integrity"
NORMALIZED_CAPABILITY = "quotation_verify.normalized"
_MODE_CAPABILITIES = {
    FRESH_CAPABILITY: "source_verify",
    COMPARE_CAPABILITY: "source_verify",
    INTEGRITY_CAPABILITY: "source_verify",
    NORMALIZED_CAPABILITY: "quotation_verify",
}
_RETRIEVAL_CAPABILITIES = (RENDER_CAPABILITY, CHALLENGE_CAPABILITY, AUTO_RENDER_CAPABILITY)
_INTERACT = "browser_interact"
_WEB_OPEN = "web_open"
_WEB_SEARCH = "web_search"
_ARTIFACT_GET = "artifact_get"
_FORMAT_ORDER = {name: index for index, name in enumerate(get_args(Format))}
_DEGRADED = "a provider for this function is degraded; results may be incomplete"
_STANDING_IN = (
    "a processor configured for {formats} is unavailable now; the available ones answer in its place and may "
    "read less of the content's structure"
)
ASYNC_SUPPORTED = (
    'asynchronous execution is supported: with execution.mode "async" the call returns an operation, '
    "followed with operation_status and operation_results"
)
# Public limit name -> global provider configuration limit.
_LIMITS = {
    "max_output_bytes": "max_output_bytes",
    "max_download_bytes": "max_download_bytes",
    "max_timeout_ms": "timeout_ms",
    "max_concurrency": "max_concurrency",
}


def public_limits(config: ProviderConfig) -> dict[str, int]:
    """The operator's global limits that a consumer may plan around."""
    limits = config.data["limits"]
    reported = {public: int(limits[name]) for public, name in _LIMITS.items()}
    reported["max_batch_items"] = retrieval_settings(config).max_batch_urls
    return reported


class CapabilitiesHandler:
    def __init__(
        self,
        *,
        registry: ToolRegistry,
        providers: ProviderSet,
        requirements: Mapping[str, Sequence[str]],
        profile_name: str,
        profile: frozenset[str],
        limits: Mapping[str, int],
        notes: Mapping[str, Callable[[], str]] | None = None,
        asynchronous: frozenset[str] = frozenset(),
        retrieval: RetrievalSettings | None = None,
        upload_problem: Callable[[], str | None] | None = None,
        formats: Mapping[str, Collection[str]] | None = None,
        interpreter: Interpreter | None = None,
    ) -> None:
        """``requirements`` maps every implemented tool to the provider capabilities it needs (empty for core tools).

        ``notes`` adds a service-level statement to an enabled tool's limitations, read at each call.
        ``asynchronous`` names the tools that accept ``execution.mode: "async"`` in this deployment.
        ``retrieval`` holds the operator's web acquisition settings; the defaults apply when omitted.
        ``upload_problem`` says why uploads cannot be taken now, or None when they can; omitted when the
        deployment takes no uploads, and then ``upload`` is not reported.
        ``formats`` limits a tool to the formats it processes: only an instance that declares a needed capability
        for one of them serves the tool, and only those formats are reported for it.
        ``interpreter`` reports what may be sent to a model; without it, nothing may.
        """
        if "capabilities_get" not in requirements:
            raise ValueError("requirements must declare capabilities_get, as for every implemented tool")
        unknown = set(requirements) - set(registry.tool_names)
        if unknown:
            raise ValueError(f"requirements name unknown tools: {sorted(unknown)}")
        self._tools = registry.tool_names
        self._providers = providers
        self._requirements = {tool: tuple(needed) for tool, needed in requirements.items()}
        self._profile_name = profile_name
        self._profile = profile
        self._limits = dict(limits)
        self._notes = dict(notes or {})
        self._asynchronous = asynchronous
        self._retrieval = retrieval or RetrievalSettings()
        self._upload_problem = upload_problem
        self._tool_formats = {tool: frozenset(allowed) for tool, allowed in (formats or {}).items()}
        self._interpreter = interpreter

    def semantic_issues(self, arguments: Mapping[str, Any]) -> Sequence[Issue]:
        return ()

    async def __call__(self, invocation: Invocation) -> ToolOutcome:
        context = invocation.context
        visible = [tool for tool in self._tools if tool in self._profile and tool in context.permissions]
        requested = invocation.arguments.get("tools")
        if requested is None:
            entries = [self._entry(tool) for tool in visible]
            if _INTERACT in visible:
                entries.append(self._authenticate_entry(invocation))
            if _WEB_OPEN in visible:
                entries += [self._retrieval_entry(name, invocation, visible) for name in _RETRIEVAL_CAPABILITIES]
                entries.append(self._cache_entry(visible))
            if _WEB_SEARCH in visible:
                entries.append(self._retrieve_entry(visible))
            if self._upload_problem is not None and _ARTIFACT_GET in visible:
                entries.append(self._upload_entry(invocation))
            if any(tool in visible for tool in _INTELLIGENCE_TOOLS):
                entries.append(self._intelligence_entry(invocation))
            entries += [
                self._model_entry(name, invocation, visible)
                for name, (tool, _) in _MODEL_CAPABILITIES.items()
                if tool in visible
            ]
            entries += [self._mode_entry(name, visible) for name, tool in _MODE_CAPABILITIES.items() if tool in visible]
        else:
            entries = []
            for name in dict.fromkeys(requested):
                if name == AUTHENTICATE_CAPABILITY:
                    entries.append(self._authenticate_entry(invocation))
                elif name in _RETRIEVAL_CAPABILITIES:
                    entries.append(self._retrieval_entry(name, invocation, visible))
                elif name == CACHE_CAPABILITY:
                    entries.append(self._cache_entry(visible))
                elif name == RETRIEVE_CAPABILITY:
                    entries.append(self._retrieve_entry(visible))
                elif name in _MODE_CAPABILITIES:
                    entries.append(self._mode_entry(name, visible))
                elif name == INTELLIGENCE_CAPABILITY:
                    entries.append(self._intelligence_entry(invocation))
                elif name in _MODEL_CAPABILITIES:
                    entries.append(self._model_entry(name, invocation, visible))
                elif name == UPLOAD_CAPABILITY and self._upload_problem is not None:
                    entries.append(self._upload_entry(invocation))
                elif name in visible:
                    entries.append(self._entry(name))
                elif name in self._tools:
                    entries.append({"name": name, "status": "disabled"})
                else:
                    entries.append({"name": name, "status": "unsupported"})
        result: dict[str, Any] = {
            "service": "grenslan",
            "service_version": __version__,
            "contract_version": "1.0",
            "profile": context.profile or self._profile_name,
            "capabilities": entries,
        }
        if self._limits:
            result["limits"] = self._limits
        return ToolOutcome(status=Status.COMPLETED, result=result)

    def _authenticate_entry(self, invocation: Invocation) -> dict[str, Any]:
        """Whether the caller may supply and type user logins: it holds the permission and the profile allows it."""
        permissions = invocation.context.permissions
        holds = AUTHENTICATE_PERMISSION in permissions and AUTHENTICATE_PERMISSION in self._profile
        return {"name": AUTHENTICATE_CAPABILITY, "status": "enabled" if holds else "disabled"}

    def _intelligence_entry(self, invocation: Invocation) -> dict[str, Any]:
        """Whether the caller may send content to a model: it holds ``intelligence`` and the profile allows it."""
        holds = self._holds(invocation, INTELLIGENCE_PERMISSION)
        return {"name": INTELLIGENCE_CAPABILITY, "status": "enabled" if holds else "disabled"}

    def _model_entry(self, name: str, invocation: Invocation, visible: Sequence[str]) -> dict[str, Any]:
        """What the tool may send to a model for this caller: ``enabled`` with the instances that serve it and the
        capabilities they serve, ``unavailable`` when instances declare it and none serves, else ``disabled``."""
        tool, wanted = _MODEL_CAPABILITIES[name]
        interpreter = self._interpreter
        if interpreter is None or tool not in visible or not self._holds(invocation, INTELLIGENCE_PERMISSION):
            return {"name": name, "status": "disabled"}
        if wanted == ("model_ocr",):
            declared, serving = self._model_ocr(interpreter)
            served = ["model_ocr"] if serving else []
        else:
            declared = sorted({found for capability in wanted for found in interpreter.declaring(capability)})
            served = [capability for capability in wanted if interpreter.serving(capability)]
            serving = sorted({found for capability in served for found in interpreter.serving(capability)})
        if serving:
            limitations = [f"serves {', '.join(served)}"]
            return {"name": name, "status": "enabled", "providers": serving, "limitations": limitations}
        return {"name": name, "status": "unavailable" if declared else "disabled"}

    def _model_ocr(self, interpreter: Interpreter) -> tuple[list[str], list[str]]:
        """The model-assisted OCR instances configured, and those that may read now: serving themselves, through
        an intelligence instance that serves ``model_ocr``."""
        declared = [
            provider_id
            for provider_id in self._providers.declaring("ocr", "ocr.recognize")
            if any(
                item.capability == "ocr.recognize" and item.model_assisted
                for item in getattr(self._providers.description(provider_id), "capabilities", ())
            )
        ]
        eligible = self._providers.eligible("ocr", "ocr.recognize")
        serving = [
            provider_id
            for provider_id in declared
            if provider_id in eligible and interpreter.serving("model_ocr", interpreter.reads_through(provider_id))
        ]
        return declared, serving

    def _upload_entry(self, invocation: Invocation) -> dict[str, Any]:
        """Whether the caller may upload: it holds the permission, the profile allows it and uploads can run.

        Why they cannot run is a fact about the host, so it is not reported.
        """
        assert self._upload_problem is not None  # noqa: S101 - reported only when the deployment takes uploads
        if not self._holds(invocation, UPLOAD_PERMISSION):
            status = "disabled"
        else:
            status = "enabled" if self._upload_problem() is None else "unavailable"
        return {"name": UPLOAD_CAPABILITY, "status": status}

    def _retrieval_entry(self, name: str, invocation: Invocation, visible: Sequence[str]) -> dict[str, Any]:
        """Whether browser rendering, challenge waiting or automatic rendering applies to this caller.

        Each is disabled unless the caller can use ``web_open``, it is advertised and a browser provider
        can open sessions, so no capability is offered that the service could not carry out.
        """
        if not self._renderable(visible):
            return {"name": name, "status": "disabled"}
        renders = self._holds(invocation, RENDER_PERMISSION)
        if name == CHALLENGE_CAPABILITY:
            enabled = self._holds(invocation, CHALLENGE_PERMISSION) and self._retrieval.challenges != "refuse"
        elif name == AUTO_RENDER_CAPABILITY:
            enabled = renders and self._retrieval.auto_render
        else:
            enabled = renders
        return {"name": name, "status": "enabled" if enabled else "disabled"}

    def _cache_entry(self, visible: Sequence[str]) -> dict[str, Any]:
        """Whether ``web_open`` keeps a retrieval cache this caller's freshness choices can use (TC-062 Freshness)."""
        enabled = _WEB_OPEN in visible and self.advertised(_WEB_OPEN) and self._retrieval.cache_max_entries > 0
        return {"name": CACHE_CAPABILITY, "status": "enabled" if enabled else "disabled"}

    def _retrieve_entry(self, visible: Sequence[str]) -> dict[str, Any]:
        """Whether ``web_search`` can retrieve its results for this caller (TC-013 Capability)."""
        if not self.advertised(_WEB_OPEN):
            status = "unavailable"
        elif _WEB_SEARCH in visible and _WEB_OPEN in visible and _ARTIFACT_GET in visible:
            status = "enabled"
        else:
            status = "disabled"
        return {"name": RETRIEVE_CAPABILITY, "status": status}

    def _mode_entry(self, name: str, visible: Sequence[str]) -> dict[str, Any]:
        """A verification tool's mode, reported only with the tool itself; ``disabled`` when it is not visible."""
        if _MODE_CAPABILITIES[name] not in visible:
            status = "disabled"
        elif name == NORMALIZED_CAPABILITY:
            status = "enabled"
        elif name == INTEGRITY_CAPABILITY:
            status = "enabled" if _ARTIFACT_GET in visible else "disabled"
        elif not self.advertised(_WEB_OPEN):
            status = "unavailable"
        else:
            status = "enabled" if _WEB_OPEN in visible and _ARTIFACT_GET in visible else "disabled"
        return {"name": name, "status": status}

    def _renderable(self, visible: Sequence[str]) -> bool:
        if _WEB_OPEN not in visible or not self.advertised(_WEB_OPEN):
            return False
        return bool(self._providers.eligible("browser", "browser.session"))

    def _holds(self, invocation: Invocation, permission: str) -> bool:
        return permission in invocation.context.permissions and permission in self._profile

    def advertised(self, tool: str) -> bool:
        """Whether ``tool`` is implemented and not ``disabled``: an enabled instance declares all it needs.

        A tool whose providers are declared but not serving now (``unavailable``)
        is still advertised; calling it answers ``provider_unavailable``.
        """
        needed = self._requirements.get(tool)
        if needed is None:
            return False
        for requirement in needed:
            capability, _, category = requirement.partition("#")
            family = capability_family(capability)
            declared = self._providers.declaring(family, capability)  # type: ignore[arg-type]
            if not any(self._serves(tool, p, capability, category) for p in declared):
                return False
        return True

    def _serves(self, tool: str, provider_id: str, capability: str, category: str) -> bool:
        """Whether the instance covers ``capability`` for ``category`` and for a format ``tool`` processes."""
        if not self._covers(provider_id, capability, category):
            return False
        allowed = self._tool_formats.get(tool)
        return allowed is None or not allowed.isdisjoint(self._formats([provider_id], capability))

    def _covers(self, provider_id: str, capability: str, category: str) -> bool:
        """Whether the instance declares ``capability`` for ``category``; any instance covers an empty category."""
        if not category:
            return True
        description = self._providers.description(provider_id)
        return description is not None and any(
            declaration.capability == capability and category in declaration.categories
            for declaration in description.capabilities
        )

    def _formats(self, provider_ids: Sequence[str], capability: str) -> list[str]:
        """The formats the instances declare ``capability`` for, in the public order."""
        found: set[str] = set()
        for provider_id in provider_ids:
            description = self._providers.description(provider_id)
            for declaration in description.capabilities if description is not None else ():
                if declaration.capability == capability:
                    found.update(declaration.formats)
        return sorted(found, key=_FORMAT_ORDER.__getitem__)

    def _entry(self, tool: str) -> dict[str, Any]:
        needed = self._requirements.get(tool)
        if needed is None:
            return {"name": tool, "status": "unsupported"}
        status = "enabled"
        formats: set[str] = set()
        limitations: list[str] = []
        for requirement in needed:
            capability, _, category = requirement.partition("#")
            family = capability_family(capability)
            eligible = self._providers.eligible(family, capability)  # type: ignore[arg-type]
            serving = [p for p in eligible if self._serves(tool, p, capability, category)]
            if not serving:
                declaring = self._providers.declaring(family, capability)  # type: ignore[arg-type]
                declared = [p for p in declaring if self._serves(tool, p, capability, category)]
                status = "unavailable" if declared and status != "disabled" else "disabled"
                continue
            declaring = self._providers.declaring(family, capability)  # type: ignore[arg-type]
            idle = [p for p in declaring if p not in serving and self._serves(tool, p, capability, category)]
            idle_formats = [
                item for item in self._formats(idle, capability) if item in self._tool_formats.get(tool, (item,))
            ]
            standing_in = _STANDING_IN.format(formats=", ".join(idle_formats) or "this function")
            if idle and standing_in not in limitations:
                limitations.append(standing_in)
            for provider_id in serving:
                if self._providers.state(provider_id) == "degraded" and _DEGRADED not in limitations:
                    limitations.append(_DEGRADED)
                description = self._providers.description(provider_id)
                for declaration in description.capabilities if description is not None else ():
                    if declaration.capability == capability:
                        formats.update(declaration.formats)
                        limitations += [item for item in declaration.limitations if item not in limitations]
        if (allowed := self._tool_formats.get(tool)) is not None:
            formats &= allowed
        entry: dict[str, Any] = {"name": tool, "status": status}
        if status == "enabled":
            if formats:
                entry["formats"] = sorted(formats, key=_FORMAT_ORDER.__getitem__)
            note = self._notes.get(tool)
            text = None if note is None else note()
            if text:
                limitations.append(text)
            if tool in self._asynchronous:
                limitations.append(ASYNC_SUPPORTED)
            if limitations:
                entry["limitations"] = limitations
        return entry
