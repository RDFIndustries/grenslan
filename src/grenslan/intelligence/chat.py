"""An intelligence provider over a chat API: one request per call, its answer read as text (PC-048 through PC-053).

Each API is a ``Dialect``: how a request body is built and where its answer is.
The provider is the same for every dialect. It serves only the capabilities its
instance configures, sends the capability's fixed instruction and the material
framed as data, and returns the answer as one generated passage covering
everything it was sent. The answer is text and nothing more: it is never parsed
for instructions, and anything else in the reply, such as a model's reasoning,
is ignored. An empty answer, a reply without one, or one larger than the
instance's ``max_output_bytes`` is refused; an answer the model stopped at its
output limit is returned with a ``resource_limit`` issue, never as complete.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import anyio

from grenslan import __version__
from grenslan.intelligence.prompts import framed, instruction
from grenslan.intelligence.transport import ModelFailure, ModelTransport
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    Capability,
    CapabilityDeclaration,
    Coverage,
    Health,
    IntelligenceRequest,
    IntelligenceResult,
    Issue,
    IssueCode,
    LifecycleContext,
    Locator,
    Outcome,
    Passage,
    Processing,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    ScalarFields,
)
from grenslan.providers.registry import ConfigurationProblem, Implementation, InstanceSettings

SUPPORTED_PLATFORMS = ("linux-x86_64", "linux-aarch64")
MATERIAL_SETTINGS = ("temperature", "top_p", "seed", "max_output_tokens")
"""The material settings an instance may configure, in the order they are recorded."""
TRUNCATED = "the model stopped at its output limit; the output is incomplete"
_WHOLE = Locator(type="whole")


@dataclass(frozen=True, slots=True)
class Image:
    media_type: str
    data: bytes


@dataclass(frozen=True, slots=True)
class Message:
    """What one request carries: the fixed instruction, the framed text (if any) and the images."""

    system: str
    text: str
    images: tuple[Image, ...]


@dataclass(frozen=True, slots=True)
class Answer:
    content: str
    model: str | None
    truncated: bool


@dataclass(frozen=True, slots=True)
class Dialect:
    implementation_id: str
    chat_path: str
    health_path: str
    manifest: Path
    build: Callable[[str, Message, Mapping[str, Any]], dict[str, Any]]
    """The request body for the model name, the message and the configured material settings."""
    read: Callable[[Mapping[str, Any]], Answer]
    """The answer in a reply; raises ``ModelFailure`` when the reply carries none."""


def answer_text(value: Any) -> str:
    """The answer, when it is a nonempty string; anything else is refused as no answer."""
    if not isinstance(value, str) or not value.strip():
        raise ModelFailure("extraction_failed", "the model's reply has no answer text")
    return value


def reported_model(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


class ChatProvider:
    def __init__(
        self,
        dialect: Dialect,
        transport: ModelTransport,
        *,
        model: str,
        capabilities: Sequence[str],
        material: Mapping[str, Any],
        max_input_bytes: int,
    ) -> None:
        self._dialect = dialect
        self._transport = transport
        self._model = model
        self._capabilities = tuple(capabilities)
        self._material = {name: material[name] for name in MATERIAL_SETTINGS if name in material}
        self._max_input_bytes = max_input_bytes

    def _declared(self) -> tuple[Capability, ...]:
        return tuple(cast(Capability, f"intelligence.{name}") for name in self._capabilities)

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=self._dialect.implementation_id,
            family="intelligence",
            contract_version="1.0",
            implementation_version=__version__,
            capabilities=tuple(
                CapabilityDeclaration(capability=capability, model_assisted=capability == "intelligence.model_ocr")
                for capability in self._declared()
            ),
            supported_platforms=SUPPORTED_PLATFORMS,
            dependency_manifest_id=self._dialect.implementation_id,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        try:
            await self._transport.start()
        except ModelFailure as failure:
            health = Health(state="unavailable", unavailable_capabilities=self._declared(), issues=(failure.issue,))
            return ProviderResult(outcome="failed", value=health, issues=(failure.issue,))
        return ProviderResult(outcome="completed", value=await self.health(context))

    async def health(self, context: LifecycleContext) -> Health:
        if await self._transport.healthy():
            return Health(state="ready")
        issue = Issue(code="provider_unavailable", message="the model endpoint is not answering", retryable=True)
        return Health(state="unavailable", unavailable_capabilities=self._declared(), issues=(issue,))

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        await self._transport.stop()
        return ProviderResult(outcome="completed", value=None)

    async def interpret(
        self, request: IntelligenceRequest, context: ProviderExecutionContext
    ) -> ProviderResult[IntelligenceResult]:
        if request.capability not in self._capabilities:
            return _failed("unsupported_capability", f"this instance is not configured for {request.capability}")
        if request.capability == "translation" and not request.target_language:
            return _failed("invalid_request", "translation needs a target language")
        try:
            message = await self._message(request, context)
        except ModelFailure as failure:
            return ProviderResult(outcome="failed", value=None, issues=(failure.issue,))
        body = self._dialect.build(self._model, message, self._material)
        try:
            reply = await self._send(body, context)
            answer = self._dialect.read(reply)
        except ModelFailure as failure:
            outcome: Outcome = "timed_out" if failure.issue.code == "timeout" else "failed"
            if failure.issue.code == "cancelled":
                outcome = "cancelled"
            return ProviderResult(outcome=outcome, value=None, issues=(failure.issue,))
        processing = Processing(
            method="ocr" if request.capability == "model_ocr" else request.capability,
            kind="ocr" if request.capability == "model_ocr" else "generated",
            implementation_id=self._dialect.implementation_id,
            model=answer.model or self._model,
            material_configuration=self._recorded(request),
            target_language=request.target_language if request.capability == "translation" else None,
            model_assisted=request.capability == "model_ocr",
        )
        passage = Passage(
            locator=_WHOLE, processing=processing, text=answer.content, uncertain=request.capability == "model_ocr"
        )
        if answer.truncated:
            coverage = Coverage(complete=False, inspected=(_WHOLE,), description=TRUNCATED)
            issue = Issue(code="resource_limit", message=TRUNCATED)
            return ProviderResult(outcome="partial", value=IntelligenceResult((passage,), coverage), issues=(issue,))
        return ProviderResult(
            outcome="completed", value=IntelligenceResult((passage,), Coverage(complete=True, inspected=(_WHOLE,)))
        )

    def _recorded(self, request: IntelligenceRequest) -> ScalarFields:
        recorded: list[tuple[str, Any]] = list(self._material.items())
        if request.capability == "translation" and request.target_language:
            recorded.append(("target_language", request.target_language))
        return tuple(recorded)

    async def _message(self, request: IntelligenceRequest, context: ProviderExecutionContext) -> Message:
        """Read the inputs: text is framed as data, images are carried as they are."""
        if sum(resource.size_bytes for resource in request.resources) > self._max_input_bytes:
            raise ModelFailure("resource_limit", f"the input exceeds the instance's {self._max_input_bytes} bytes")
        texts: list[str] = []
        images: list[Image] = []
        for resource in request.resources:
            data = bytearray()
            async for chunk in context.resources.read(resource):
                data += chunk
                if len(data) > self._max_input_bytes:
                    raise ModelFailure(
                        "resource_limit", f"the input exceeds the instance's {self._max_input_bytes} bytes"
                    )
            media_type = resource.media_type.split(";")[0].strip().lower()
            if media_type.startswith("text/"):
                try:
                    texts.append(bytes(data).decode("utf-8"))
                except UnicodeDecodeError:
                    raise ModelFailure("invalid_request", "the text input is not UTF-8") from None
            elif media_type.startswith("image/"):
                images.append(Image(media_type, bytes(data)))
            else:
                raise ModelFailure("unsupported_capability", f"a model cannot be sent {media_type}")
        system = instruction(request.capability, prompt=request.prompt, target_language=request.target_language)
        text = framed("\n\n".join(texts)) if texts else framed("(the attached image)")
        return Message(system, text, tuple(images))

    async def _send(self, body: dict[str, Any], context: ProviderExecutionContext) -> Mapping[str, Any]:
        remaining = context.deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise ModelFailure("timeout", "the request deadline has passed", retryable=True)
        if context.cancellation.requested():
            raise ModelFailure("cancelled", "the request was canceled")
        reply: Mapping[str, Any] | None = None
        failure: ModelFailure | None = None
        canceled = False
        async with anyio.create_task_group() as tasks:

            async def watch() -> None:
                nonlocal canceled
                await context.cancellation.wait()
                canceled = True
                tasks.cancel_scope.cancel()

            async def send() -> None:
                nonlocal reply, failure
                with anyio.move_on_after(remaining):
                    try:
                        reply = await self._transport.post_json(self._dialect.chat_path, body, timeout=remaining)
                    except ModelFailure as error:
                        failure = error
                tasks.cancel_scope.cancel()

            tasks.start_soon(watch)
            tasks.start_soon(send)
        if failure is not None:
            raise failure
        if canceled:
            raise ModelFailure("cancelled", "the request was canceled")
        if reply is None:
            raise ModelFailure("timeout", "the model did not answer in time", retryable=True)
        return reply


def _failed(code: IssueCode, message: str) -> ProviderResult[IntelligenceResult]:
    return ProviderResult(outcome="failed", value=None, issues=(Issue(code=code, message=message),))


def _problem(location: str, reason: str) -> ConfigurationProblem:
    return ConfigurationProblem(location, reason)


def create(dialect: Dialect, instance: InstanceSettings) -> ChatProvider:
    """A provider for ``instance``; refuses settings under which it could never send anything safely."""
    settings = instance.settings
    disclosure = instance.disclosure_scope
    if disclosure is None or not (disclosure["allow_document_content"] or disclosure["allow_images"]):
        raise _problem("/disclosure_scope", "must allow document content or images, or nothing could be sent")
    endpoint = settings["endpoint"]
    https = urlsplit(endpoint["url"]).scheme == "https"
    if "private_ca_ref" in endpoint and not https:
        raise _problem("/endpoint/private_ca_ref", "a private CA applies only to an https endpoint")
    if "credential_ref" in settings and not https:
        raise _problem("/credential_ref", "a credential is sent only to an https endpoint")
    if instance.secret is not None and not disclosure["allow_credentials"]:
        raise _problem("/disclosure_scope", "must allow credentials when a credential is configured")
    assert instance.network_scope is not None  # noqa: S101 - required with an endpoint by the configuration schema
    intelligence = settings["intelligence"]
    limits = instance.limits
    transport = ModelTransport(
        endpoint["url"],
        NetworkPolicy.from_scope(instance.network_scope),
        timeout=int(limits["timeout_ms"]) / 1000,
        max_bytes=int(limits["max_output_bytes"]),
        resolver=instance.resolver,
        health_path=dialect.health_path,
        credential=instance.secret,
        private_ca=instance.private_ca,
    )
    return ChatProvider(
        dialect,
        transport,
        model=intelligence["model"],
        capabilities=intelligence["capabilities"],
        material=intelligence.get("material_configuration", {}),
        max_input_bytes=int(limits["max_input_bytes"]),
    )


def implementation(dialect: Dialect) -> Implementation:
    return Implementation(
        implementation_id=dialect.implementation_id,
        family="intelligence",
        factory=lambda instance: create(dialect, instance),
        manifest=dialect.manifest,
        settings_schema=None,
    )
