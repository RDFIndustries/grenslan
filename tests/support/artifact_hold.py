"""Hold artifact verification in integration tests, and wait for the service to reach a state meanwhile.

A transfer hashes the retained file in a worker thread before it sends anything.
Holding that hash lets a test change the artifact or the service while the
transfer is in progress, then let it go on and see what it answers.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from grenslan.service import artifacts as artifact_module
from grenslan.service.artifacts import ArtifactStore
from grenslan.service.context import InvocationContext


@dataclass(frozen=True)
class HeldVerification:
    """``measuring`` is set once a verification starts; it then waits until ``resume`` is set."""

    measuring: threading.Event = field(default_factory=threading.Event)
    resume: threading.Event = field(default_factory=threading.Event)


def hold_measure(monkeypatch: pytest.MonkeyPatch) -> HeldVerification:
    """Hold every artifact verification until the returned ``resume`` is set (for at most 10 seconds)."""
    held = HeldVerification()
    measure = artifact_module._measure

    def held_measure(descriptor: int) -> tuple[int, str]:
        held.measuring.set()
        held.resume.wait(10)
        return measure(descriptor)

    monkeypatch.setattr(artifact_module, "_measure", held_measure)
    return held


async def until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    """Poll ``condition`` until it holds, failing after ``timeout`` seconds."""
    ends = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < ends, "the condition did not hold in time"
        await asyncio.sleep(0.01)


def has_expired(store: ArtifactStore, context: InvocationContext, artifact_id: str) -> Callable[[], bool]:
    """A condition that holds once ``context``'s artifact is described as expired."""

    def expired() -> bool:
        artifact = store.describe(context, artifact_id).artifact
        return artifact is not None and artifact["availability"] == "expired"

    return expired
