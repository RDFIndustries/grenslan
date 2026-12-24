"""Nothing is sent to a model unless the caller, the instance and its disclosure scope all allow it (AD-401, PC-051).

Every check runs again before each attempt, including on fallback to another
instance, and a refusal sends nothing at all (T-430, T-458).
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import anyio
import pytest
from outbound_fixtures import StaticResolver

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.envelope import IssueCode
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation
from grenslan.service.intelligence import Image, Interpreter, Material, is_local
from grenslan.service.profiles import profile_tools

from intelligence_fixtures import disclosure, intelligence_config
from model_fixtures import ModelServer, Reply, model_server

pytestmark = pytest.mark.gate("A-G06", "A-G08")

HOLDER = frozenset({"document_read", "image_inspect", "intelligence"})
TEXT = Material(text="The river rose two meters overnight.")
IMAGE = Material(images=(Image(b"\x89PNG\r\n\x1a\n fixture", "image/png"),))


def invocation(permissions: frozenset[str] = HOLDER) -> Invocation:
    context = InvocationContext(
        application_id="app-a", user_id=None, agent_id=None, instance_id=None, permissions=permissions
    )
    return Invocation(request_id="req-1", tool="document_read", arguments={}, context=context)


@contextmanager
def two_servers() -> Iterator[tuple[ModelServer, ModelServer]]:
    with model_server("ollama") as a, model_server("openai") as b:
        yield a, b


@asynccontextmanager
async def interpreter(
    config: dict[str, Any], profile: str = "full", resolver: Any = system_resolver
) -> AsyncIterator[Interpreter]:
    registry = builtin_registry()
    validated = validate_provider_config(config, registry.specs())
    providers = await ProviderSet.start(validated, registry, resolver=resolver)
    try:
        yield Interpreter(providers, validated, profile=profile_tools(profile))
    finally:
        await providers.shutdown()


def config_for(a: ModelServer, b: ModelServer, **kw: Any) -> dict[str, Any]:
    return intelligence_config({"model-a": (a, "ollama"), "model-b": (b, "openai-compatible")}, **kw)


async def interpret(
    gate: Interpreter, material: Material = TEXT, *, capability: str = "summarization", **kw: Any
) -> Any:
    options = {"prompt": None, "target_language": None, "provider": None, **kw}
    permissions = options.pop("permissions", HOLDER)
    return await gate.interpret(invocation(permissions), capability, material, deadline=time.monotonic() + 5, **options)


async def test_an_answer_names_its_instance_and_model() -> None:
    with two_servers() as (a, b):
        a.script(Reply.text("Summary.", model="m-1"))
        async with interpreter(config_for(a, b)) as gate:
            found = await interpret(gate)
    assert found.passage.text == "Summary."
    assert found.passage.processing.model == "m-1"
    assert found.provider_id == "model-a"
    assert found.issues == []
    assert b.chats == []


async def test_without_the_permission_nothing_is_sent() -> None:
    with two_servers() as (a, b):
        async with interpreter(config_for(a, b)) as gate:
            refusal = gate.refusal(invocation(HOLDER - {"intelligence"}), "summarization", sends_images=False,
                                   sends_prompt=False, provider=None)  # fmt: skip
            found = await interpret(gate, permissions=HOLDER - {"intelligence"})
    assert refusal is not None
    assert refusal.code is IssueCode.ACCESS_RESTRICTED
    assert found.passage is None
    assert [issue.code for issue in found.issues] == [IssueCode.ACCESS_RESTRICTED]
    assert (a.chats, b.chats) == ([], [])


async def test_a_profile_without_the_permission_sends_nothing() -> None:
    with two_servers() as (a, b):
        async with interpreter(config_for(a, b), profile="technical") as gate:
            found = await interpret(gate)
    assert [issue.code for issue in found.issues] == [IssueCode.ACCESS_RESTRICTED]
    assert (a.chats, b.chats) == ([], [])


@pytest.mark.parametrize(
    ("scope", "material", "prompt"),
    [
        (disclosure(allow_images=False), IMAGE, None),
        (disclosure(allow_document_content=False), TEXT, None),
        (disclosure(allow_query=False), TEXT, "dates only"),
    ],
    ids=["images", "document-content", "prompt"],
)
async def test_a_disclosure_scope_that_refuses_sends_nothing(
    scope: dict[str, bool], material: Material, prompt: str | None
) -> None:
    with two_servers() as (a, b):
        config = config_for(a, b, scopes={"model-a": scope, "model-b": scope})
        async with interpreter(config) as gate:
            found = await interpret(gate, material, capability="vision" if material is IMAGE else "summarization",
                                    prompt=prompt)  # fmt: skip
    assert found.passage is None
    assert [issue.code for issue in found.issues] == [IssueCode.ACCESS_RESTRICTED]
    assert (a.chats, b.chats) == ([], [])


async def test_an_external_endpoint_needs_allow_external() -> None:
    """A DNS name is external even when it resolves to loopback, so the instance is refused before sending."""
    resolver = StaticResolver({"models.test": ["127.0.0.1"]})
    with two_servers() as (a, b):
        urls = {
            "model-a": a.url.replace("127.0.0.1", "models.test"),
            "model-b": b.url.replace("127.0.0.1", "models.test"),
        }
        async with interpreter(config_for(a, b, urls=urls), resolver=resolver) as gate:
            found = await interpret(gate)
    assert found.passage is None
    assert (a.chats, b.chats) == ([], [])
    assert a.seen, "the instance was serving (its health was checked) when it was refused"
    assert [issue.code for issue in found.issues] == [IssueCode.ACCESS_RESTRICTED]
    assert "allow_external" in found.issues[0].message


async def test_a_retryable_failure_falls_back_to_the_next_instance() -> None:
    with two_servers() as (a, b):
        a.script(Reply.status_only(503))
        b.script(Reply.text("From b."))
        async with interpreter(config_for(a, b)) as gate:
            found = await interpret(gate)
    assert found.passage.text == "From b."
    assert found.provider_id == "model-b"
    assert [(issue.code, issue.provider) for issue in found.issues] == [(IssueCode.PROVIDER_UNAVAILABLE, "model-a")]


async def test_a_failure_that_is_not_retryable_does_not_fall_back() -> None:
    with two_servers() as (a, b):
        a.script(Reply.malformed())
        async with interpreter(config_for(a, b)) as gate:
            found = await interpret(gate)
    assert found.passage is None
    assert [issue.code for issue in found.issues] == [IssueCode.EXTRACTION_FAILED]
    assert b.chats == []


async def test_fallback_checks_disclosure_again_for_each_instance() -> None:
    with two_servers() as (a, b):
        config = config_for(a, b, scopes={"model-a": disclosure(allow_document_content=False)})
        b.script(Reply.text("From b."))
        async with interpreter(config) as gate:
            found = await interpret(gate)
    assert found.provider_id == "model-b"
    assert a.chats == []
    assert len(b.chats) == 1


async def test_a_named_provider_is_the_only_one_tried() -> None:
    with two_servers() as (a, b):
        b.script(Reply.status_only(503))
        async with interpreter(config_for(a, b)) as gate:
            found = await interpret(gate, provider="model-b")
            unknown = gate.refusal(invocation(), "summarization", sends_images=False, sends_prompt=False,
                                   provider="model-z")  # fmt: skip
    assert found.passage is None
    assert a.chats == []
    assert unknown is not None
    assert unknown.code is IssueCode.UNSUPPORTED_CAPABILITY


async def test_an_undeclared_capability_is_unsupported() -> None:
    with two_servers() as (a, b):
        config = config_for(a, b, capabilities={"model-a": ["summarization"], "model-b": ["summarization"]})
        async with interpreter(config) as gate:
            found = await interpret(gate, capability="translation", target_language="de")
    assert [issue.code for issue in found.issues] == [IssueCode.UNSUPPORTED_CAPABILITY]


async def test_intelligence_switched_off_is_unsupported() -> None:
    with two_servers() as (a, b):
        async with interpreter(config_for(a, b, enabled=False)) as gate:
            found = await interpret(gate)
    assert [issue.code for issue in found.issues] == [IssueCode.UNSUPPORTED_CAPABILITY]
    assert (a.seen, b.seen) == ([], [])


async def test_a_declared_instance_that_is_not_serving_is_unavailable() -> None:
    with two_servers() as (a, b):
        a.healthy = b.healthy = False
        async with interpreter(config_for(a, b)) as gate:
            found = await interpret(gate)
    assert [issue.code for issue in found.issues] == [IssueCode.PROVIDER_UNAVAILABLE]
    assert (a.chats, b.chats) == ([], [])


async def test_concurrent_units_never_exceed_the_instance_concurrency() -> None:
    with two_servers() as (a, b):
        a.default = Reply.slow(0.2, Reply.text("ok"))
        config = config_for(a, b, limits={"model-a": {"timeout_ms": 5000, "max_concurrency": 1}})
        async with interpreter(config) as gate:
            results: list[Any] = []

            async def one() -> None:
                results.append(await interpret(gate, provider="model-a"))

            async with anyio.create_task_group() as tasks:
                for _ in range(3):
                    tasks.start_soon(one)
    assert [found.passage.text for found in results] == ["ok", "ok", "ok"]
    assert a.max_in_flight == 1
    assert len(a.chats) == 3


async def test_a_call_waiting_for_a_busy_model_past_its_deadline_times_out_unsent() -> None:
    with two_servers() as (a, b):
        a.default = Reply.slow(1.0, Reply.text("ok"))
        config = config_for(a, b, limits={"model-a": {"timeout_ms": 5000, "max_concurrency": 1}})
        async with interpreter(config) as gate:
            found: list[Any] = []

            async def waiting() -> None:
                await anyio.sleep(0.1)
                found.append(
                    await gate.interpret(
                        invocation(),
                        "summarization",
                        TEXT,
                        prompt=None,
                        target_language=None,
                        provider="model-a",
                        deadline=time.monotonic() + 0.3,
                    )
                )

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(interpret, gate)
                tasks.start_soon(waiting)
    (late,) = found
    assert late.passage is None
    assert [issue.code.value for issue in late.issues] == ["timeout"]
    assert "busy" in late.issues[0].message
    assert len(a.chats) == 1


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://localhost:11434", True),
        ("http://127.0.0.1:11434", True),
        ("https://10.0.0.5/v1", True),
        ("http://[::1]:8000/v1", True),
        ("http://192.168.1.20:11434", True),
        ("http://ollama.lan:11434", False),
        ("https://8.8.8.8/v1", False),
        ("https://api.example.com/v1", False),
    ],
)
def test_only_localhost_and_private_address_literals_are_local(url: str, local: bool) -> None:
    assert is_local(url) is local
