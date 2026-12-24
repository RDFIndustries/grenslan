"""The checks before anything is sent to a model, and the choice of instance (AD-401, PC-051, TC-057).

Before each attempt, and again on fallback, content goes to an instance only when:

1. the caller holds the ``intelligence`` permission and its profile allows it;
2. optional intelligence is on and the instance declares the capability and is serving;
3. the instance's disclosure scope allows what is sent: ``allow_document_content`` for text,
   ``allow_images`` for images, ``allow_query`` for a consumer's prompt, and ``allow_external``
   unless the endpoint is local (``localhost`` or an IP literal in a loopback or private range;
   any other host name counts as external, whatever it resolves to).

The content itself is always the caller's own: it comes from the caller's own
representations, read under the caller's context. A refusal sends nothing.

Instances are tried in configured route order, narrowed to the caller's
``provider`` when named; a retryable failure moves on to the next, and every
failed attempt is reported. Each instance answers at most ``max_concurrency``
requests at once; more wait, within the call's deadline.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import Any, Protocol
from urllib.parse import urlsplit

import anyio

from grenslan.config.provider_config import ProviderConfig
from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.intelligence.inputs import HeldInputs
from grenslan.providers import contract as pc
from grenslan.providers.runtime import ProviderSet
from grenslan.service.dispatch import Invocation
from grenslan.service.profiles import INTELLIGENCE_PERMISSION

_LOGGER = logging.getLogger(__name__)
NOTHING_SENT = "nothing was sent"


@dataclass(frozen=True, slots=True)
class Image:
    data: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class Material:
    """What one request sends: the unit's text, or its images."""

    text: str | None = None
    images: tuple[Image, ...] = ()


@dataclass(slots=True)
class Interpreted:
    """A model's answer for one unit and the instance that gave it, or why there is none.

    ``issues`` holds every failed attempt and refusal, attributed to the instance it concerns.
    """

    passage: pc.Passage | None
    provider_id: str | None
    issues: list[Issue] = field(default_factory=list)
    performed_at: float = 0.0


def is_local(url: str) -> bool:
    """Whether the endpoint is on this host or a private network by address: ``localhost`` or a private IP literal."""
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


class _Cancellation:
    def __init__(self) -> None:
        self._event = anyio.Event()

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def cancel(self) -> None:
        self._event.set()


class Interpreter:
    def __init__(
        self,
        providers: ProviderSet,
        config: ProviderConfig,
        *,
        profile: frozenset[str],
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._providers = providers
        self._config = config
        self._profile = profile
        self._clock = clock
        self._wall = wall

    @property
    def enabled(self) -> bool:
        return bool(self._config.data["optional_intelligence_enabled"])

    def reads_through(self, ocr_id: str) -> str | None:
        """The intelligence instance the model-assisted OCR instance ``ocr_id`` reads through."""
        settings = self._config.data["providers"].get(ocr_id, {}).get("ocr") or {}
        named = settings.get("intelligence_provider")
        return str(named) if named is not None else None

    def holds(self, invocation: Invocation) -> bool:
        return INTELLIGENCE_PERMISSION in invocation.context.permissions and INTELLIGENCE_PERMISSION in self._profile

    def declaring(self, capability: str, provider: str | None = None) -> tuple[str, ...]:
        if not self.enabled:
            return ()
        found = self._providers.declaring("intelligence", f"intelligence.{capability}")
        return tuple(provider_id for provider_id in found if provider in (None, provider_id))

    def serving(self, capability: str, provider: str | None = None) -> tuple[str, ...]:
        if not self.enabled:
            return ()
        found = self._providers.eligible("intelligence", f"intelligence.{capability}")
        return tuple(provider_id for provider_id in found if provider in (None, provider_id))

    def max_input_bytes(self, capability: str, provider: str | None = None) -> int:
        """The most one request may send for ``capability``: the smallest input limit of the instances serving it."""
        return self._least(capability, provider, "max_input_bytes")

    def max_pixels(self, capability: str, provider: str | None = None) -> int:
        """The most pixels one image sent for ``capability`` may have, by the instances serving it."""
        return self._least(capability, provider, "max_pixels")

    def _least(self, capability: str, provider: str | None, name: str) -> int:
        limits = [int(self._providers.limits(found)[name]) for found in self.serving(capability, provider)]
        return min(limits) if limits else 0

    def refusal(
        self,
        invocation: Invocation,
        capability: str,
        *,
        sends_images: bool,
        sends_prompt: bool,
        provider: str | None,
    ) -> Issue | None:
        """Why no instance could be sent this capability's material for this caller, or None when one could."""
        if not self.holds(invocation):
            return Issue(
                IssueCode.ACCESS_RESTRICTED, f"the caller does not hold the intelligence permission; {NOTHING_SENT}"
            )
        if not self.declaring(capability, provider):
            reason = "optional intelligence is not enabled" if not self.enabled else f"no instance serves {capability}"
            if provider is not None and self.enabled:
                reason = f"the intelligence provider {provider!r} does not serve {capability}"
            return Issue(IssueCode.UNSUPPORTED_CAPABILITY, f"{reason}; {NOTHING_SENT}")
        serving = self.serving(capability, provider)
        if not serving:
            return Issue(
                IssueCode.PROVIDER_UNAVAILABLE,
                f"no intelligence provider for {capability} is available now; {NOTHING_SENT}",
                retryable=True,
            )
        refusals = [self._disclosure(provider_id, sends_images, sends_prompt) for provider_id in serving]
        if all(refusals):
            return Issue(IssueCode.ACCESS_RESTRICTED, f"{refusals[0]}; {NOTHING_SENT}", provider=serving[0])
        return None

    def _disclosure(self, provider_id: str, images: bool, prompt: bool) -> str | None:
        """Why the instance's disclosure scope refuses this material, or None when it allows it."""
        settings = self._config.data["providers"][provider_id]
        scope: dict[str, Any] = self._config.data["disclosure_scopes"][settings["disclosure_scope"]]
        if images and not scope["allow_images"]:
            return "the provider's disclosure scope does not allow images (allow_images)"
        if not images and not scope["allow_document_content"]:
            return "the provider's disclosure scope does not allow document content (allow_document_content)"
        if prompt and not scope["allow_query"]:
            return "the provider's disclosure scope does not allow the consumer's prompt (allow_query)"
        if not is_local(settings["endpoint"]["url"]) and not scope["allow_external"]:
            return "the provider's endpoint is external and its disclosure scope does not allow that (allow_external)"
        return None

    async def interpret(
        self,
        invocation: Invocation,
        capability: str,
        material: Material,
        *,
        prompt: str | None,
        target_language: str | None,
        provider: str | None,
        deadline: float,
    ) -> Interpreted:
        """The first answer for ``material`` from an instance that may be sent it, trying each in route order."""
        images = bool(material.images)
        refused = self.refusal(
            invocation, capability, sends_images=images, sends_prompt=bool(prompt), provider=provider
        )
        if refused is not None:
            return Interpreted(None, None, [refused])
        issues: list[Issue] = []
        request = pc.IntelligenceRequest(
            capability,  # type: ignore[arg-type]
            (),
            prompt=prompt,
            target_language=target_language,
        )
        for provider_id in self.serving(capability, provider):
            # Checked again for each attempt: the instance may differ from the one the first check allowed.
            reason = self._disclosure(provider_id, images, bool(prompt))
            if reason is not None:
                continue
            if not self.holds(invocation):
                break
            outcome = await self._attempt(invocation, provider_id, request, material, deadline)
            if isinstance(outcome, pc.ProviderResult):
                issues += [_attributed(item, provider_id) for item in outcome.issues]
                if outcome.value is not None and outcome.value.passages:
                    return Interpreted(outcome.value.passages[0], provider_id, issues, self._wall())
                if not any(item.retryable for item in outcome.issues):
                    break
            else:
                issues.append(outcome)
                if not outcome.retryable:
                    break
        if not issues:
            issues.append(Issue(IssueCode.PROVIDER_UNAVAILABLE, f"no intelligence provider answered; {NOTHING_SENT}"))
        return Interpreted(None, None, issues)

    async def _attempt(
        self,
        invocation: Invocation,
        provider_id: str,
        request: pc.IntelligenceRequest,
        material: Material,
        deadline: float,
    ) -> pc.ProviderResult[pc.IntelligenceResult] | Issue:
        remaining = deadline - self._clock()
        if remaining <= 0:
            return Issue(
                IssueCode.TIMEOUT, "the call's deadline passed before the model was asked", provider=provider_id
            )
        with anyio.move_on_after(remaining) as waiting:
            await self._providers.limiter(provider_id).acquire()
        if waiting.cancelled_caught:
            return Issue(
                IssueCode.TIMEOUT,
                "the model was busy with other requests until the call's deadline",
                retryable=True,
                provider=provider_id,
            )
        try:
            return await self._call(invocation, provider_id, request, material, deadline)
        finally:
            self._providers.limiter(provider_id).release()

    async def _call(
        self,
        invocation: Invocation,
        provider_id: str,
        request: pc.IntelligenceRequest,
        material: Material,
        deadline: float,
    ) -> pc.ProviderResult[pc.IntelligenceResult] | Issue:
        try:
            instance = self._providers.provider(provider_id)
        except LookupError:
            return Issue(
                IssueCode.PROVIDER_UNAVAILABLE, "the model is not available", retryable=True, provider=provider_id
            )
        seconds = min(deadline - self._clock(), self._providers.timeout_seconds(provider_id))
        text = ((material.text.encode("utf-8"), "text/plain; charset=utf-8"),) if material.text is not None else ()
        inputs = HeldInputs(text + tuple((image.data, image.media_type) for image in material.images))
        cancellation = _Cancellation()
        limits = self._providers.limits(provider_id)
        context = pc.ProviderExecutionContext(
            request_id=invocation.request_id,
            operation_id=None,
            provider_id=provider_id,
            deadline_monotonic=self._clock() + seconds,
            limits=pc.Limits(**{item.name: int(limits[item.name]) for item in fields(pc.Limits)}),
            budget_handle=invocation.request_id,
            resource_scope=tuple(inputs.resources),
            resources=inputs,
            cancellation=cancellation,
            network_scope_id=provider_id,
            disclosure_scope_id=provider_id,
        )
        sent = pc.IntelligenceRequest(
            request.capability,
            tuple(inputs.resources),
            prompt=request.prompt,
            target_language=request.target_language,
        )
        result: pc.ProviderResult[pc.IntelligenceResult] | None = None
        with anyio.move_on_after(seconds) as scope:
            try:
                result = await instance.interpret(sent, context)
            except anyio.get_cancelled_exc_class():
                cancellation.cancel()
                raise
            except Exception as error:  # noqa: BLE001 - provider failures are contained, never surfaced raw
                _LOGGER.warning("provider %s: an interpretation failed (%s)", provider_id, type(error).__name__)
                return Issue(IssueCode.INTERNAL_ERROR, "the model call failed", provider=provider_id)
        if scope.cancelled_caught or result is None:
            cancellation.cancel()
            return Issue(IssueCode.TIMEOUT, "the model did not answer in time", retryable=True, provider=provider_id)
        return result


def _attributed(issue: pc.Issue, provider_id: str) -> Issue:
    return Issue(
        IssueCode(issue.code),
        issue.message,
        retryable=issue.retryable,
        provider=provider_id,
        retry_after_ms=issue.retry_after_ms,
    )


@dataclass(frozen=True, slots=True)
class OcrRoute:
    """The OCR instance a call names to the core, or None for the first conventional one serving; whether it is
    model-assisted; and why model assistance the call opted into is not used, if it is not."""

    provider: str | None
    model: bool = False
    issue: Issue | None = None


class _OcrInstances(Protocol):
    def model_assisted_ocr(self, format: str) -> tuple[str, ...]: ...

    def ocr_serving(self, format: str, provider: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]: ...


def route_ocr(
    interpreter: Interpreter | None,
    instances: _OcrInstances,
    invocation: Invocation,
    format: str,
    *,
    opted: bool,
    named: str | None,
) -> OcrRoute | Issue:
    """Which OCR instance recognizes ``format`` for this call (TC-057).

    Conventional OCR is the default. A model-assisted instance is used only when the call opts in, the caller may
    send the image to the intelligence instance it reads through, and both are serving: the one named, or else the
    first in route order. Opting in permits model assistance and never forces it: when none can be used,
    conventional OCR answers with the reason. Naming a model-assisted instance without opting in is refused.
    """
    models = instances.model_assisted_ocr(format)
    if named is not None and named in models and not opted:
        return Issue(
            IssueCode.INVALID_REQUEST,
            f"the OCR provider {named!r} is model-assisted; the call opts in to use it",
            retryable=False,
        )
    if not opted or (named is not None and named not in models):
        return OcrRoute(named)
    candidates = (named,) if named is not None else models
    first: Issue | None = None
    for candidate in candidates:
        refusal = _model_ocr_refusal(interpreter, instances, invocation, format, candidate)
        if refusal is None:
            return OcrRoute(candidate, model=True)
        first = first or refusal
    if first is None:
        first = Issue(
            IssueCode.UNSUPPORTED_CAPABILITY, f"no model-assisted OCR provider recognizes {format}", retryable=False
        )
    return OcrRoute(None, issue=not_used(first))


def not_used(reason: Issue) -> Issue:
    """``reason`` as the limitation of an answer given by conventional OCR instead of the model."""
    return Issue(
        reason.code,
        f"model-assisted OCR was not used, and conventional OCR answered: {reason.message}",
        retryable=reason.retryable,
        provider=reason.provider,
    )


def _model_ocr_refusal(
    interpreter: Interpreter | None, instances: _OcrInstances, invocation: Invocation, format: str, candidate: str
) -> Issue | None:
    if interpreter is None:
        return Issue(IssueCode.UNSUPPORTED_CAPABILITY, f"optional intelligence is not configured; {NOTHING_SENT}")
    refusal = interpreter.refusal(
        invocation,
        "model_ocr",
        sends_images=True,
        sends_prompt=False,
        provider=interpreter.reads_through(candidate),
    )
    if refusal is not None:
        return refusal
    if candidate not in instances.ocr_serving(format, candidate)[0]:
        return Issue(
            IssueCode.PROVIDER_UNAVAILABLE,
            f"the model-assisted OCR provider is not available now; {NOTHING_SENT}",
            retryable=True,
            provider=candidate,
        )
    return None
