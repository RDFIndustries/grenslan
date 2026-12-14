"""Admission control: one arrival-ordered queue, global and per-application limits (EXECUTION-DESIGN.md E1)."""

from __future__ import annotations

from collections.abc import Callable

import anyio
import pytest

from grenslan.service.admission import Admission, AdmissionRefused, is_heavy

pytestmark = pytest.mark.gate("F-G11")


def admission(max_concurrent: int = 2, per_application: int = 2, waiting: int = 4) -> Admission:
    return Admission(max_concurrent=max_concurrent, max_per_application=per_application, max_waiting=waiting)


async def hold(gate: Admission, application: str, release: anyio.Event, entered: list[str], name: str) -> None:
    async with gate.slot(application, wait_seconds=5):
        entered.append(name)
        await release.wait()


async def settle() -> None:
    for _ in range(5):
        await anyio.sleep(0)


async def test_global_limit_queues_then_refuses() -> None:
    gate = admission(max_concurrent=2, per_application=2, waiting=1)
    release = anyio.Event()
    entered: list[str] = []
    async with anyio.create_task_group() as group:
        group.start_soon(hold, gate, "a", release, entered, "first")
        group.start_soon(hold, gate, "b", release, entered, "second")
        await settle()
        group.start_soon(hold, gate, "c", release, entered, "queued")
        await settle()
        assert entered == ["first", "second"]
        with pytest.raises(AdmissionRefused) as refused:
            async with gate.slot("d", wait_seconds=5):
                raise AssertionError("not admitted")
        assert refused.value.issue.code == "rate_limited"
        assert refused.value.issue.retryable is True
        assert refused.value.retry_after_ms is not None
        assert refused.value.retry_after_ms >= 1000
        release.set()
    assert entered == ["first", "second", "queued"]
    assert gate.running() == 0


async def test_application_at_limit_does_not_block_other_application() -> None:
    gate = admission(max_concurrent=4, per_application=1, waiting=4)
    release = anyio.Event()
    entered: list[str] = []
    async with anyio.create_task_group() as group:
        group.start_soon(hold, gate, "a", release, entered, "a1")
        await settle()
        group.start_soon(hold, gate, "a", release, entered, "a2")
        await settle()
        group.start_soon(hold, gate, "b", release, entered, "b1")
        await settle()
        assert entered == ["a1", "b1"]
        assert gate.running("a") == 1
        release.set()
    assert sorted(entered) == ["a1", "a2", "b1"]


async def test_fifo_across_sync_and_async_entries() -> None:
    gate = admission(max_concurrent=1, per_application=1, waiting=4)
    release = anyio.Event()
    order: list[str] = []
    releases: list[Callable[[], None]] = []

    def start(name: str) -> Callable[[Callable[[], None]], None]:
        def started(done: Callable[[], None]) -> None:
            order.append(name)
            releases.append(done)

        return started

    async with anyio.create_task_group() as group:
        group.start_soon(hold, gate, "a", release, order, "sync-1")
        await settle()
        gate.enqueue("b", start("async-1"))
        group.start_soon(hold, gate, "c", release, order, "sync-2")
        await settle()
        gate.enqueue("d", start("async-2"))
        release.set()
        await settle()
        assert order == ["sync-1", "async-1"]
        releases.pop(0)()
        await settle()
        assert order[:3] == ["sync-1", "async-1", "sync-2"]
    await settle()
    assert order == ["sync-1", "async-1", "sync-2", "async-2"]
    releases.pop(0)()
    assert gate.running() == 0


async def test_slot_released_on_exception_and_cancellation() -> None:
    gate = admission(max_concurrent=1)
    with pytest.raises(RuntimeError):
        async with gate.slot("a", wait_seconds=1):
            raise RuntimeError("handler failed")
    assert gate.running() == 0
    with anyio.move_on_after(0.05):
        async with gate.slot("a", wait_seconds=1):
            await anyio.sleep(10)
    assert gate.running() == 0


async def test_canceled_waiter_leaves_the_queue() -> None:
    gate = admission(max_concurrent=1, waiting=1)
    release = anyio.Event()
    entered: list[str] = []
    async with anyio.create_task_group() as group:
        group.start_soon(hold, gate, "a", release, entered, "holder")
        await settle()
        with anyio.move_on_after(0.05):
            async with gate.slot("b", wait_seconds=5):
                raise AssertionError("not admitted")
        assert gate.waiting() == 0
        group.start_soon(hold, gate, "c", release, entered, "next")
        await settle()
        release.set()
    assert entered == ["holder", "next"]


async def test_wait_bounded() -> None:
    gate = admission(max_concurrent=1)
    release = anyio.Event()
    async with anyio.create_task_group() as group:
        group.start_soon(hold, gate, "a", release, [], "holder")
        await settle()
        with pytest.raises(AdmissionRefused) as refused:
            async with gate.slot("b", wait_seconds=0.05):
                raise AssertionError("not admitted")
        assert refused.value.issue.code == "rate_limited"
        assert gate.waiting() == 0
        release.set()


async def test_withdrawn_operation_is_never_started() -> None:
    gate = admission(max_concurrent=1)
    release = anyio.Event()
    started: list[str] = []
    async with anyio.create_task_group() as group:
        group.start_soon(hold, gate, "a", release, [], "holder")
        await settle()
        ticket = gate.enqueue("b", lambda done: started.append("b"))
        assert gate.withdraw(ticket) is True
        release.set()
    await settle()
    assert started == []
    assert gate.withdraw(ticket) is False


async def test_closed_admission_refuses_unavailable() -> None:
    gate = admission()
    gate.close()
    with pytest.raises(AdmissionRefused) as refused:
        async with gate.slot("a", wait_seconds=1):
            raise AssertionError("not admitted")
    assert refused.value.issue.code == "provider_unavailable"
    with pytest.raises(AdmissionRefused):
        gate.enqueue("a", lambda done: None)


async def test_a_start_that_releases_at_once_leaves_the_queue_consistent() -> None:
    gate = admission(max_concurrent=1, per_application=1)
    started: list[int] = []

    def start(index: int) -> Callable[[Callable[[], None]], None]:
        def begin(release: Callable[[], None]) -> None:
            started.append(index)
            release()

        return begin

    async with anyio.create_task_group() as group:
        release_holder = anyio.Event()
        entered: list[str] = []
        group.start_soon(hold, gate, "app", release_holder, entered, "holder")
        await settle()
        for index in range(3):
            gate.enqueue("app", start(index))
        release_holder.set()
    assert started == [0, 1, 2]
    assert gate.running() == 0
    assert gate.waiting() == 0


async def heavy_hold(gate: Admission, release: anyio.Event, entered: list[str], name: str) -> None:
    async with gate.slot("a", wait_seconds=5, heavy=True):
        entered.append(name)
        await release.wait()


@pytest.mark.gate("R-G20")
async def test_heavy_work_leaves_the_reserved_slots_to_light_work() -> None:
    """Heavy calls hold at most ``max_concurrent - reserved_light`` slots; a light call behind a waiting heavy one
    still starts, and the heavy one starts when a heavy slot frees (T-442)."""
    gate = Admission(max_concurrent=3, max_per_application=3, max_waiting=4, reserved_light=1)
    heavy_release, light_release = anyio.Event(), anyio.Event()
    entered: list[str] = []
    async with anyio.create_task_group() as group:
        group.start_soon(heavy_hold, gate, heavy_release, entered, "h1")
        group.start_soon(heavy_hold, gate, heavy_release, entered, "h2")
        await settle()
        group.start_soon(heavy_hold, gate, anyio.Event(), entered, "h3")
        await settle()
        group.start_soon(hold, gate, "b", light_release, entered, "light")
        await settle()
        assert entered == ["h1", "h2", "light"]
        assert gate.running() == 3
        light_release.set()
        await settle()
        assert entered == ["h1", "h2", "light"]  # the freed slot is the reserved one
        heavy_release.set()
        await settle()
        assert entered == ["h1", "h2", "light", "h3"]
        group.cancel_scope.cancel()
    assert gate.running() == 0


@pytest.mark.gate("R-G20")
async def test_a_queued_heavy_operation_waits_for_a_heavy_slot() -> None:
    gate = Admission(max_concurrent=2, max_per_application=2, max_waiting=4, reserved_light=1)
    started: list[str] = []
    releases: list[Callable[[], None]] = []

    def start(name: str) -> Callable[[Callable[[], None]], None]:
        def begin(release: Callable[[], None]) -> None:
            started.append(name)
            releases.append(release)

        return begin

    gate.enqueue("a", start("h1"), heavy=True)
    gate.enqueue("a", start("h2"), heavy=True)
    gate.enqueue("a", start("light"))
    assert started == ["h1", "light"]
    releases[0]()
    assert started == ["h1", "light", "h2"]
    releases[1]()
    releases[2]()
    assert gate.running() == 0


def test_the_reserve_must_leave_a_slot_for_heavy_work() -> None:
    with pytest.raises(ValueError, match="reserved"):
        Admission(max_concurrent=2, max_per_application=2, max_waiting=1, reserved_light=2)
    Admission(max_concurrent=2, max_per_application=2, max_waiting=1, reserved_light=0)


@pytest.mark.parametrize(
    ("tool", "arguments", "heavy"),
    [
        ("web_search", {"query": "q"}, False),
        ("web_search", {"query": "q", "retrieve": {"max_sources": 2}}, True),
        ("image_search", {"query": "q"}, False),
        ("web_open", {}, True),
        ("web_traverse", {}, True),
        ("browser_navigate", {}, True),
        ("browser_session_close", {}, False),
        ("artifact_get", {}, False),
        ("operation_status", {}, False),
        ("document_open", {}, True),
        ("source_verify", {}, True),
        ("a_tool_not_yet_known", {}, True),
    ],
)
def test_which_calls_are_heavy(tool: str, arguments: dict[str, object], heavy: bool) -> None:
    assert is_heavy(tool, arguments) is heavy
