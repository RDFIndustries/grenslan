"""Shared fixtures for artifact store tests: a store factory, a fake clock, wall and reach, and caller contexts."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from grenslan.contracts.registry import PACKAGED_REGISTRY
from grenslan.search.cursors import Owner
from grenslan.service.artifacts import ARTIFACT_TOOL, URI_PREFIX, ArtifactSettings, ArtifactStore, CaptureFacts
from grenslan.service.budget import ByteBudget
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation

LIFETIME_SECONDS = 600.0
WALL = 1_800_000_000.0
TOTAL_BYTES = 1_000_000

APP_A = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
APP_B = InvocationContext("app-b", "user-1", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
OTHER_USER = InvocationContext("app-a", "user-2", "agent-1", "i-1", permissions=frozenset({ARTIFACT_TOOL}))
NO_FETCH = InvocationContext("app-a", "user-1", "agent-1", "i-1")
"""The same owner as ``APP_A``, but not permitted to fetch artifacts."""


class Clock:
    """A settable time source, used for both the monotonic clock and the wall."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class FakeReach:
    reaching: set[tuple[object, Owner]] = field(default_factory=set)
    callbacks: list[Callable[[], None]] = field(default_factory=list)

    def still_reaches(self, principal: object, owner: Owner, tool: str) -> bool:
        return tool == ARTIFACT_TOOL and (principal, owner) in self.reaching

    def on_replace(self, callback: Callable[[], None]) -> None:
        self.callbacks.append(callback)

    def replace(self) -> None:
        for callback in list(self.callbacks):
            callback()


def fetchable(context: InvocationContext) -> bool:
    return ARTIFACT_TOOL in context.permissions


@dataclass
class Harness:
    store: ArtifactStore
    budget: ByteBudget
    root: Path
    clock: Clock
    wall: Clock
    reach: FakeReach

    @property
    def directory(self) -> Path:
        """This store's per-process directory under ``root``."""
        (directory,) = self.root.glob("grenslan-artifacts-*")
        return directory


def make_harness(
    root: Path,
    *,
    total_bytes: int = TOTAL_BYTES,
    per_application: int | None = None,
    retain_after_delivery: float | None = None,
) -> Harness:
    budget = ByteBudget(total_bytes)
    clock, wall, reach = Clock(1000.0), Clock(WALL), FakeReach()
    settings = ArtifactSettings(LIFETIME_SECONDS, retain_after_delivery, total_bytes, per_application)
    store = ArtifactStore(budget, settings, fetchable=fetchable, root=root, reach=reach, clock=clock, wall=wall)
    return Harness(store, budget, root, clock, wall, reach)


def invocation(context: InvocationContext = APP_A, principal: object = "principal-a") -> Invocation:
    return Invocation(
        request_id="req_" + secrets.token_hex(8), tool="web_open", arguments={}, context=context, principal=principal
    )


def facts(final_url: str = "https://example.test/page", *, method: str = "http") -> CaptureFacts:
    return CaptureFacts(method=method, requested_url="https://example.test/", final_url=final_url, captured_at=WALL)  # type: ignore[arg-type]


async def chunks(pieces: Iterable[bytes]) -> AsyncIterator[bytes]:
    for piece in pieces:
        yield piece


def _validator(definition: str) -> Draft202012Validator:
    document: dict[str, Any] = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
    schema = {"$schema": document["$schema"], "$defs": document["$defs"], **document["$defs"][definition]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


ARTIFACT_SCHEMA = _validator("Artifact")
CAPTURE_SCHEMA = _validator("Capture")


def assert_valid(validator: Draft202012Validator, instance: Any) -> None:
    errors = [error.message for error in validator.iter_errors(instance)]
    assert not errors, errors


def malformed_uris(valid: str) -> Iterator[str]:
    """Near misses of the well-formed artifact URI ``valid``; none of them names an artifact."""
    token = valid.removeprefix(URI_PREFIX + "art_")
    yield valid.upper()
    yield URI_PREFIX.upper() + "art_" + token
    yield URI_PREFIX + "ART_" + token
    yield URI_PREFIX + "art_" + token[:-1] + "%41"
    yield URI_PREFIX + "art%5F" + token
    yield valid + "/"
    yield valid + "?x=1"
    yield valid + "#top"
    yield "grenslan://artifact/art_" + token
    yield "https://artifacts/art_" + token
    yield "art_" + token
    yield URI_PREFIX + "art_" + token[:-1]
    yield URI_PREFIX + "art_" + token + "A"
    yield URI_PREFIX + "art_" + token[:-1] + "="
    yield URI_PREFIX + "art_" + token[:-1] + "+"
    yield " " + valid
    yield valid + "\n"
    yield URI_PREFIX
