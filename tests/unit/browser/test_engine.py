"""The Chromium engine runs one confined browser worker per engine handle.

These tests need no browser: a stand-in worker returns a stand-in connection
to its controller host, and a loss is reported as the service's side of that
connection reports it, through ``ChromiumEngine.lose``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from outbound_fixtures import StaticResolver
from retrieval_fixtures import Cancel

from grenslan.browser.engine import ENGINE_ID, ChromiumEngine, WorkerLike
from grenslan.browser.executable import PinnedExecutable
from grenslan.browser.worker import BrowserWorkerUnavailable, WorkerSettings
from grenslan.network.backend import Resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    BrowserPersona,
    BrowserProfile,
    EngineHandle,
    EngineLaunch,
)

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)
SETTINGS = WorkerSettings(trust_anchors=(), startup_timeout_s=30)
PROFILE = BrowserProfile("plain", ENGINE_ID, (1280, 800), identity="engine")


class FakeConnection:
    """What the engine keeps of a worker's connection: only its browser version is read."""

    def __init__(self, version: str = "141.0.7390.37") -> None:
        self.browser_version = version
        self.native_identity = {"platform": "Linux", "brands": [{"brand": "Chromium", "version": "141"}]}


class FakeWorker:
    """A worker whose start succeeds, fails, never finishes, or finishes only once released."""

    def __init__(
        self,
        settings: WorkerSettings,
        *,
        error: BaseException | None = None,
        hang: bool = False,
        block_s: float = 0,
        release: asyncio.Event | None = None,
    ) -> None:
        self.settings = settings
        self.connection = FakeConnection()
        self.error = error
        self.hang = hang
        self.block_s = block_s
        self.release = release
        self.started = asyncio.Event()
        self.stops = 0
        self.on_stop: Callable[[], None] | None = None
        self.allowances: list[int] = []
        self.downloads_directory = Path("/worker/downloads")

    async def start(self) -> Any:
        self.started.set()
        time.sleep(self.block_s)
        if self.hang:
            await asyncio.Event().wait()
        while self.release is not None and not self.release.is_set():
            # A start that cannot be interrupted: it finishes only once released.
            with contextlib.suppress(asyncio.CancelledError):
                await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.connection

    async def stop(self) -> None:
        self.stops += 1
        if self.on_stop is not None:
            self.on_stop()

    def renew_egress(self, allowance: int) -> None:
        self.allowances.append(allowance)

    @property
    def egress_remaining(self) -> int:
        return self.allowances[-1] if self.allowances else self.settings.max_bytes


class Factory:
    def __init__(self, **worker_options: Any) -> None:
        self.worker_options = worker_options
        self.workers: list[FakeWorker] = []

    def __call__(self, settings: WorkerSettings, policy: NetworkPolicy, resolver: Resolver) -> WorkerLike:
        worker = FakeWorker(settings, **self.worker_options)
        self.workers.append(worker)
        return cast(WorkerLike, worker)


def engine(factory: Factory, lost: list[str] | None = None, settings: WorkerSettings = SETTINGS) -> ChromiumEngine:
    return ChromiumEngine(
        settings,
        POLICY,
        resolver=StaticResolver({}),
        on_lost=None if lost is None else lost.append,
        worker_factory=factory,
    )


def launch(handle: str = "h1") -> EngineLaunch:
    return EngineLaunch(ENGINE_ID, handle, PROFILE)


async def test_launch_returns_the_requested_handle_and_exposes_its_connection() -> None:
    factory = Factory()
    chromium = engine(factory)
    result = await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    assert result.outcome == "completed"
    assert result.value == EngineHandle("h1")
    worker = factory.workers[0]
    assert cast(object, chromium.connection("h1")) is worker.connection
    assert chromium.version("h1") == "141.0.7390.37"
    assert worker.stops == 0
    # The worker's own startup timeout is cut to what is left of the deadline.
    assert 0 < worker.settings.startup_timeout_s <= 10
    with pytest.raises(KeyError):
        chromium.connection("unknown")
    with pytest.raises(KeyError):
        chromium.version("unknown")


async def test_a_desktop_profile_s_browser_starts_with_the_user_agent_of_the_browser_s_version() -> None:
    """The version and the browser's own identity are read from a browser started only for that, once."""
    factory = Factory()
    chromium = engine(factory)
    desktop = dataclasses.replace(PROFILE, identity="desktop")
    chrome = (
        "--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/141.0.0.0 Safari/537.36"
    )
    for handle in ("h1", "h2"):
        result = await chromium.launch_within(EngineLaunch(ENGINE_ID, handle, desktop), time.monotonic() + 10, Cancel())
        assert result.outcome == "completed"
    first, second, third = factory.workers
    assert first.settings.extra_arguments == ()
    assert first.settings.report_identity is True
    assert first.stops == 1
    assert second.settings.native_identity == first.connection.native_identity
    assert second.settings.report_identity is False
    assert chrome in second.settings.extra_arguments
    assert chrome in third.settings.extra_arguments
    assert (second.stops, third.stops) == (0, 0)


async def test_a_browser_that_does_not_start_to_tell_its_identity_fails_the_launch() -> None:
    factory = Factory(error=BrowserWorkerUnavailable("no namespaces"))
    chromium = engine(factory)
    desktop = dataclasses.replace(PROFILE, identity="desktop")
    result = await chromium.launch_within(EngineLaunch(ENGINE_ID, "h1", desktop), time.monotonic() + 10, Cancel())
    assert result.outcome == "failed"
    assert result.issues[0].code == "provider_unavailable"
    assert len(factory.workers) == 1
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_the_startup_timeout_never_exceeds_the_worker_setting() -> None:
    factory = Factory()
    chromium = engine(factory, settings=WorkerSettings(trust_anchors=(), startup_timeout_s=5))
    await chromium.launch_within(launch(), time.monotonic() + 600, Cancel())
    assert factory.workers[0].settings.startup_timeout_s == 5


async def test_a_handle_already_in_use_is_a_conflict_and_starts_nothing() -> None:
    factory = Factory()
    chromium = engine(factory)
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    result = await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    assert result.outcome == "failed"
    assert result.issues[0].code == "conflict"
    assert len(factory.workers) == 1


async def test_start_failure_is_provider_unavailable_and_stops_the_worker() -> None:
    factory = Factory(error=BrowserWorkerUnavailable("confinement unavailable: " + "x" * 5000))
    chromium = engine(factory)
    result = await chromium.launch_within(launch(), time.monotonic() + 10, Cancel())
    assert result.outcome == "failed"
    assert result.value is None
    (issue,) = result.issues
    assert issue.code == "provider_unavailable"
    assert issue.message.startswith("confinement unavailable: x")
    assert len(issue.message) == MAX_ISSUE_MESSAGE_CHARS
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_cancel_during_start_stops_the_worker_and_reports_canceled() -> None:
    factory = Factory(hang=True)
    chromium = engine(factory)
    cancel = Cancel()
    launching = asyncio.create_task(chromium.launch_within(launch(), time.monotonic() + 10, cancel))
    while not factory.workers or not factory.workers[0].started.is_set():
        await asyncio.sleep(0)
    cancel.cancel()
    result = await asyncio.wait_for(launching, 5)
    assert result.outcome == "cancelled"
    assert result.issues[0].code == "cancelled"
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_a_cancellation_requested_before_launch_starts_nothing() -> None:
    factory = Factory()
    cancel = Cancel()
    cancel.cancel()
    result = await engine(factory).launch_within(launch(), time.monotonic() + 10, cancel)
    assert result.outcome == "cancelled"
    assert factory.workers == []


async def test_canceling_the_launching_task_stops_the_worker_and_propagates() -> None:
    factory = Factory(hang=True)
    chromium = engine(factory)
    launching = asyncio.create_task(chromium.launch_within(launch(), time.monotonic() + 10, Cancel()))
    while not factory.workers or not factory.workers[0].started.is_set():
        await asyncio.sleep(0)
    launching.cancel()
    with pytest.raises(asyncio.CancelledError):
        await launching
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_a_launch_past_its_deadline_starts_nothing() -> None:
    factory = Factory()
    result = await engine(factory).launch_within(launch(), time.monotonic() - 1, Cancel())
    assert result.outcome == "timed_out"
    assert result.issues[0].code == "timeout"
    assert factory.workers == []


async def test_a_start_that_overruns_the_deadline_times_out_and_stops_the_worker() -> None:
    factory = Factory(hang=True)
    chromium = engine(factory)
    started = time.monotonic()
    result = await asyncio.wait_for(chromium.launch_within(launch(), started + 0.2, Cancel()), 5)
    assert result.outcome == "timed_out"
    assert result.issues[0].code == "timeout"
    assert time.monotonic() - started < 2
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_a_worker_failure_after_the_deadline_is_reported_as_a_timeout() -> None:
    # The stand-in blocks past the deadline before failing, as a worker whose own timeout fired would.
    factory = Factory(error=BrowserWorkerUnavailable("the browser worker did not start in time"), block_s=0.1)
    result = await engine(factory).launch_within(launch(), time.monotonic() + 0.05, Cancel())
    assert result.outcome == "timed_out"
    assert result.issues[0].code == "timeout"
    assert factory.workers[0].stops >= 1


async def test_engine_lose_stops_the_worker_and_calls_on_lost_once() -> None:
    factory = Factory()
    lost: list[str] = []
    chromium = engine(factory, lost)
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    await chromium.launch_within(launch("h2"), time.monotonic() + 10, Cancel())
    chromium.lose("h1", "oversized")
    chromium.lose("h1", "truncated")
    assert lost == ["h1"]
    await chromium.terminate(EngineHandle("h1"), None)
    assert factory.workers[0].stops == 1
    assert factory.workers[1].stops == 0
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_a_lost_handle_stays_registered_until_terminated() -> None:
    factory = Factory()
    chromium = engine(factory, [])
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    chromium.lose("h1", "oversized")
    assert cast(object, chromium.connection("h1")) is factory.workers[0].connection
    await chromium.terminate(EngineHandle("h1"), None)


async def test_on_lost_can_be_assigned_after_construction() -> None:
    factory = Factory()
    chromium = engine(factory)
    lost: list[str] = []
    chromium.on_lost = lost.append
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    chromium.lose("h1", "truncated")
    assert lost == ["h1"]


async def test_a_loss_without_a_listener_still_stops_the_worker() -> None:
    factory = Factory()
    chromium = engine(factory)
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    chromium.lose("h1", "truncated")
    await chromium.terminate(EngineHandle("h1"), None)
    assert factory.workers[0].stops >= 1


async def test_a_loss_during_terminate_or_of_an_unknown_handle_is_not_reported() -> None:
    factory = Factory()
    lost: list[str] = []
    chromium = engine(factory, lost)
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    worker = factory.workers[0]
    worker.on_stop = lambda: chromium.lose("h1", "truncated")
    result = await chromium.terminate(EngineHandle("h1"), None)
    chromium.lose("never-launched", "truncated")
    assert result.outcome == "completed"
    assert worker.stops == 1
    assert lost == []


async def test_terminate_all_waits_for_the_stop_of_a_lost_worker() -> None:
    factory = Factory()
    chromium = engine(factory, [])
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    chromium.lose("h1", "timeout")
    await chromium.terminate_all()
    assert factory.workers[0].stops == 1


async def test_terminate_is_idempotent_and_unknown_handles_complete() -> None:
    factory = Factory()
    chromium = engine(factory)
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    first = await chromium.terminate(EngineHandle("h1"), None)
    second = await chromium.terminate(EngineHandle("h1"), None)
    unknown = await chromium.terminate(EngineHandle("never-launched"), None)
    assert [first.outcome, second.outcome, unknown.outcome] == ["completed"] * 3
    assert factory.workers[0].stops == 1
    with pytest.raises(KeyError):
        chromium.connection("h1")
    with pytest.raises(KeyError):
        chromium.version("h1")


async def test_terminate_all_stops_every_worker() -> None:
    factory = Factory()
    lost: list[str] = []
    chromium = engine(factory, lost)
    for handle in ("h1", "h2", "h3"):
        await chromium.launch_within(launch(handle), time.monotonic() + 10, Cancel())
    for worker, handle in zip(factory.workers, ("h1", "h2", "h3"), strict=True):
        worker.on_stop = lambda handle=handle: chromium.lose(handle, "truncated")
    await chromium.terminate_all()
    assert [worker.stops for worker in factory.workers] == [1, 1, 1]
    assert lost == []
    with pytest.raises(KeyError):
        chromium.connection("h2")


async def started_launch(chromium: ChromiumEngine, factory: Factory, handle: str) -> asyncio.Task[Any]:
    count = len(factory.workers)
    launching = asyncio.create_task(chromium.launch_within(launch(handle), time.monotonic() + 10, Cancel()))
    while len(factory.workers) <= count or not factory.workers[-1].started.is_set():
        await asyncio.sleep(0)
    return launching


async def test_terminate_during_an_uninterruptible_start_stops_the_worker_once_it_starts() -> None:
    release = asyncio.Event()
    factory = Factory(release=release)
    chromium = engine(factory)
    launching = await started_launch(chromium, factory, "h1")
    terminating = asyncio.create_task(chromium.terminate(EngineHandle("h1"), None))
    await asyncio.sleep(0.05)
    finished_early = terminating.done()
    release.set()
    assert not finished_early, "terminate completed while the worker was still starting"
    terminated = await asyncio.wait_for(terminating, 5)
    result = await asyncio.wait_for(launching, 5)
    assert terminated.outcome == "completed"
    assert result.outcome == "cancelled"
    assert result.issues[0].code == "cancelled"
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_terminate_interrupts_a_start_in_progress() -> None:
    factory = Factory(hang=True)
    chromium = engine(factory)
    launching = await started_launch(chromium, factory, "h1")
    terminated = await asyncio.wait_for(chromium.terminate(EngineHandle("h1"), None), 5)
    finished = launching.done()
    if not finished:
        launching.cancel()
        await asyncio.gather(launching, return_exceptions=True)
    assert terminated.outcome == "completed"
    assert finished, "terminate completed while the worker was still starting"
    result = launching.result()
    assert result.outcome == "cancelled"
    assert factory.workers[0].stops >= 1
    with pytest.raises(KeyError):
        chromium.connection("h1")


async def test_terminate_all_stops_launches_in_progress_and_refuses_new_ones() -> None:
    factory = Factory()
    chromium = engine(factory)
    await chromium.launch_within(launch("running"), time.monotonic() + 10, Cancel())
    release = asyncio.Event()
    factory.worker_options["release"] = release
    launching = await started_launch(chromium, factory, "starting")
    shutting_down = asyncio.create_task(chromium.terminate_all())
    await asyncio.sleep(0.05)
    finished_early = shutting_down.done()
    release.set()
    assert not finished_early, "terminate_all completed while a worker was still starting"
    await asyncio.wait_for(shutting_down, 5)
    result = await asyncio.wait_for(launching, 5)
    assert result.outcome == "cancelled"
    assert [worker.stops >= 1 for worker in factory.workers] == [True, True]
    for handle in ("running", "starting"):
        with pytest.raises(KeyError):
            chromium.connection(handle)

    refused = await chromium.launch_within(launch("late"), time.monotonic() + 10, Cancel())
    assert refused.outcome == "failed"
    assert refused.issues[0].code == "provider_unavailable"
    assert len(factory.workers) == 2


async def test_a_canceled_terminate_all_still_stops_running_sessions() -> None:
    factory = Factory()
    chromium = engine(factory)
    await chromium.launch_within(launch("running"), time.monotonic() + 10, Cancel())
    release = asyncio.Event()
    factory.worker_options["release"] = release
    launching = await started_launch(chromium, factory, "starting")
    shutting_down = asyncio.create_task(chromium.terminate_all())
    await asyncio.sleep(0.05)
    shutting_down.cancel()
    await asyncio.sleep(0.05)
    running_stops = factory.workers[0].stops
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(shutting_down, 5)
    result = await asyncio.wait_for(launching, 5)
    assert running_stops == 1, "a canceled terminate_all left a running worker unstopped"
    assert result.outcome == "cancelled"
    assert factory.workers[1].stops >= 1
    for handle in ("running", "starting"):
        with pytest.raises(KeyError):
            chromium.connection(handle)


def test_importing_the_engine_needs_no_playwright() -> None:
    code = (
        "import sys\n"
        "sys.modules['playwright'] = None\n"
        "import grenslan.browser.engine\n"
        "assert 'grenslan.browser.worker' not in sys.modules\n"
    )
    completed = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr


async def test_trust_applies_to_later_launches_only() -> None:
    factory = Factory()
    chromium = engine(factory)
    await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())
    anchors = (Path("/run/ca/private-ca.pem"),)
    chromium.trust(anchors)
    await chromium.launch_within(launch("h2"), time.monotonic() + 10, Cancel())
    assert [worker.settings.trust_anchors for worker in factory.workers] == [(), anchors]


async def test_engine_renews_the_handles_worker() -> None:
    factory = Factory()
    chromium = engine(factory)
    for handle in ("h1", "h2"):
        assert (await chromium.launch_within(launch(handle), time.monotonic() + 10, Cancel())).outcome == "completed"
    first, second = factory.workers
    second.downloads_directory = Path("/other/downloads")
    chromium.renew_egress("h1", 4096)
    assert (first.allowances, second.allowances) == ([4096], [])
    assert (chromium.egress_remaining("h1"), chromium.egress_remaining("h2")) == (4096, second.settings.max_bytes)
    assert chromium.downloads_directory("h1") == Path("/worker/downloads")
    assert chromium.downloads_directory("h2") == Path("/other/downloads")
    with pytest.raises(KeyError):
        chromium.renew_egress("unknown", 1)
    with pytest.raises(KeyError):
        chromium.downloads_directory("unknown")
    with pytest.raises(KeyError):
        chromium.egress_remaining("unknown")
    await chromium.terminate(EngineHandle("h1"), None)
    with pytest.raises(KeyError):
        chromium.renew_egress("h1", 1)


async def test_each_launch_carries_its_own_profile_s_persona() -> None:
    factory = Factory()
    chromium = engine(factory)
    persona = BrowserProfile("win", ENGINE_ID, (1280, 800), timezone="UTC", persona=BrowserPersona(1001, "windows"))
    await chromium.launch_within(EngineLaunch(ENGINE_ID, "h1", persona), time.monotonic() + 10, Cancel())
    await chromium.launch_within(EngineLaunch(ENGINE_ID, "h2", PROFILE), time.monotonic() + 10, Cancel())
    assert [worker.settings.extra_arguments for worker in factory.workers] == [
        ("--fingerprint=1001", "--fingerprint-platform=windows", "--timezone=UTC"),
        (),
    ]


async def test_a_launch_is_refused_when_the_executable_changed(tmp_path: Path) -> None:
    browser = tmp_path / "chrome"
    browser.write_bytes(b"#!/bin/sh\n")
    browser.chmod(0o755)
    pinned = PinnedExecutable.open(browser, hashlib.sha256(b"#!/bin/sh\n").hexdigest())
    factory = Factory()
    chromium = ChromiumEngine(
        dataclasses.replace(SETTINGS, executable=pinned.path),
        POLICY,
        resolver=StaticResolver({}),
        worker_factory=factory,
        executable=pinned,
    )
    assert (await chromium.launch_within(launch("h1"), time.monotonic() + 10, Cancel())).outcome == "completed"
    browser.write_bytes(b"#!/bin/sh\nexit 1\n")
    result = await chromium.launch_within(launch("h2"), time.monotonic() + 10, Cancel())
    assert result.outcome == "failed"
    assert result.issues[0].code == "provider_unavailable"
    assert "SHA-256" in result.issues[0].message
    assert len(factory.workers) == 1
