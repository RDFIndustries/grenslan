"""The boundary between the service and a browser worker (AD-437, T-523).

The browser automation client runs in each worker's confined controller host,
and the service sees only the bounded messages of ``grenslan.browser.protocol``.
A page that pushes oversized values reaches the service only as such messages,
so the service's memory does not grow with them; a host that sends an
oversized or out-of-bound message is stopped and its call interrupted.
"""

from __future__ import annotations

import asyncio
import os
import resource
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from test_browser_navigation import LONG_ADDRESS_SCRIPT, NAVIGATED_PEAK_RSS_KIB
from test_browser_provider import FIXED, Lab, execution, in_lab, lifecycle, open_session

from grenslan.browser import protocol
from grenslan.browser.controller import ADDRESS_TOO_LONG_MESSAGE, TITLE_CHARS
from grenslan.browser.engine import ChromiumEngine
from grenslan.browser.protocol import MAX_FRAME_BYTES
from grenslan.browser.remote import LOST_MESSAGE
from grenslan.browser.worker import BrowserWorker, WorkerSettings
from grenslan.network.backend import Resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers.contract import Navigation, ObservationRequest

pytestmark = pytest.mark.browser

# A page whose script sets a 32 Mi-character title, names a frame with 32 Mi characters and writes 100,000
# console lines.
HUGE_VALUES = b"""<!doctype html><title>huge</title><body><p>huge values</p><script>
document.title = 't'.repeat(32 * 1024 * 1024);
const frame = document.createElement('iframe');
frame.name = 'n'.repeat(32 * 1024 * 1024);
frame.srcdoc = '<p>inner</p>';
document.body.appendChild(frame);
for (let i = 0; i < 100000; i++) console.log('line ' + i + ' ' + 'x'.repeat(100));
</script></body>"""


async def counting_frames(work: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Run ``work`` while recording the longest frame body the service reads from any worker."""
    read_exactly = protocol._read_exactly
    largest = 0

    async def counted(reader: asyncio.StreamReader, count: int, deadline_monotonic: float) -> bytes:
        nonlocal largest
        largest = max(largest, count)
        return await read_exactly(reader, count, deadline_monotonic)

    protocol._read_exactly = counted
    try:
        result = await work()
    finally:
        protocol._read_exactly = read_exactly
    return {**result, "largest_frame": largest}


@pytest.mark.gate("R-G06")
def test_a_page_pushing_huge_values_does_not_grow_the_service() -> None:
    """A page with a 32 Mi-character title, frame name and 100,000 console lines is navigated and observed, and
    another moves to a 64 Mi-character address. Only bounded frames reach the service, its peak RSS grows by less
    than ``NAVIGATED_PEAK_RSS_KIB``, the title arrives cut to ``TITLE_CHARS``, and the address is a failed retrieval
    as it was before the controller moved into the worker."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, engine, controller = lab.provider([FIXED])

        async def work() -> dict[str, Any]:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            peak_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            huge = await controller.navigate(
                Navigation(session.handle, lab.page("/huge", HUGE_VALUES), "load"), execution()
            )
            observed = await controller.observe(
                ObservationRequest(session.handle, ("text", "headings", "links", "elements"), 16000), execution()
            )
            moving = lab.page("/moving", f"<!doctype html><script>{LONG_ADDRESS_SCRIPT};</script>".encode())
            moved = await controller.navigate(Navigation(session.handle, moving, "load"), execution())
            peak_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return {
                "huge": (huge.outcome, huge.value.title if huge.value is not None else None),
                "observed": observed.outcome,
                "moved": (moved.outcome, [(issue.code, issue.message) for issue in moved.issues]),
                "peak_rss_kib_change": peak_after - peak_before,
                "lost": engine._sessions[session.handle].lost,
            }

        try:
            return await counting_frames(work)
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    print(
        f"huge values: navigate {result['huge'][0]}, observe {result['observed']}, 64 Mi address {result['moved'][0]};"
        f" largest frame {result['largest_frame']} bytes, peak RSS change {result['peak_rss_kib_change']} KiB"
    )
    assert result["huge"] == ("completed", "t" * TITLE_CHARS)
    assert result["observed"] in ("completed", "partial")
    assert result["moved"] == ("failed", [("retrieval_failed", ADDRESS_TOO_LONG_MESSAGE)])
    assert result["largest_frame"] <= MAX_FRAME_BYTES
    assert result["peak_rss_kib_change"] < NAVIGATED_PEAK_RSS_KIB, result["peak_rss_kib_change"]
    assert result["lost"] is False


# A stand-in controller host: the real one, but its answer to a navigation is hostile. It runs confined in place of
# the host, so the worker starts, checks its sandbox and is configured as usual.
HOSTILE_HOST = """
import json
from grenslan.browser import host
from grenslan.browser.protocol import MAX_FRAME_BYTES, encode, reply_frames
from grenslan.providers.contract import BrowserPage, ProviderResult

MODE = {mode!r}
real = host.ControllerHost._call

async def hostile(self, request_id, method, args, context_data, cancellation, link):
    if method != "navigate":
        return await real(self, request_id, method, args, context_data, cancellation, link)
    if MODE == "oversized":
        link._writer.write((MAX_FRAME_BYTES + 1).to_bytes(4, "big") + b"{{")
        await link._writer.drain()
        return
    page = BrowserPage(args[0]["session"], "p1", "https://allowed.test/", "2026-12-13T00:00:00Z", True, "t" * 10000)
    await link.send_all(reply_frames(request_id, json.dumps({{"ok": encode(ProviderResult("completed", page))}})))

host.ControllerHost._call = hostile
host.main()
"""


class HostileWorker(BrowserWorker):
    """A worker whose confined controller host answers a navigation with ``mode``'s violation."""

    def __init__(self, settings: WorkerSettings, policy: NetworkPolicy, *, resolver: Resolver, mode: str) -> None:
        super().__init__(settings, policy, resolver=resolver)
        self._mode = mode

    def _confined_command(self) -> list[str]:
        return [sys.executable, "-I", "-B", "-c", HOSTILE_HOST.format(mode=self._mode)]


def group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.gate("R-G15")
@pytest.mark.parametrize("mode", ["oversized", "out_of_bound"])
def test_a_hostile_host_is_stopped_and_the_call_interrupted(mode: str) -> None:
    """A host that answers a navigation with an oversized frame, or with a page title of 10,000 characters, has
    its worker stopped: the call answers that the browser was lost, and the worker's processes and directory are
    gone."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        provider, engine, controller = lab.provider([FIXED])
        provider._engine = engine = ChromiumEngine(
            WorkerSettings(trust_anchors=(lab.tls.ca_file,)),
            engine._policy,
            resolver=lab.resolver,
            worker_factory=lambda settings, policy, resolver: HostileWorker(
                settings, policy, resolver=resolver, mode=mode
            ),
            on_lost=provider._lost,
        )
        controller._engine = engine
        try:
            started = await provider.initialize(lifecycle())
            assert started.outcome == "completed", started.issues
            session = await open_session(provider, FIXED)
            worker = engine._sessions[session.handle].worker
            assert isinstance(worker, HostileWorker)
            group, directory = worker.process_group, worker.directory
            assert group is not None
            result = await controller.navigate(Navigation(session.handle, lab.page("/any"), "load"), execution())
            deadline = time.monotonic() + 30
            while (group_alive(group) or directory.exists()) and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            return {
                "result": (result.outcome, [(issue.code, issue.message) for issue in result.issues]),
                "alive": group_alive(group),
                "directory": directory.exists(),
            }
        finally:
            await provider.shutdown(lifecycle())

    result = in_lab(scenario)
    assert result["result"] == ("interrupted", [("interrupted", LOST_MESSAGE)])
    assert (result["alive"], result["directory"]) == (False, False)
