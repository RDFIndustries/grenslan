"""Stopping a browser worker signals only process groups that still belong to it.

A process group ID is free for reuse once its last member has been reaped.
``stop()`` therefore signals a remembered group only while it still has a live
member of this user running the launcher, the browser server or the browser,
and finishes its cleanup even if a signal is refused. These tests need no
browser: they stand in short-lived processes for the worker's.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from pathlib import Path

import pytest
from outbound_fixtures import StaticResolver

from grenslan.browser import worker as worker_module
from grenslan.browser.worker import BrowserWorker, WorkerSettings
from grenslan.network.policy import NetworkPolicy

pytestmark = pytest.mark.gate("R-G15")

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)


def stopped_worker(tmp_path: Path) -> BrowserWorker:
    worker = BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path), POLICY, resolver=StaticResolver({})
    )
    worker.directory.mkdir(mode=0o700)
    worker._created = True
    return worker


async def exited_session() -> asyncio.subprocess.Process:
    """A process that led its own session and process group, has exited and has been reaped."""
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass", start_new_session=True)
    await process.wait()
    return process


async def test_stop_does_not_signal_a_group_that_left_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda group, number: signals.append((group, number)))
    worker = stopped_worker(tmp_path)
    launcher, browser = await exited_session(), await exited_session()
    worker._process = launcher
    worker.process_group = launcher.pid
    worker.browser_process_group = browser.pid
    await worker.stop()
    await worker.stop()
    assert signals == []
    assert not worker.directory.exists()
    assert worker.process_group is None
    assert worker.browser_process_group is None


async def test_stop_finishes_cleanup_when_a_signal_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A live group whose member looks like the worker's launcher, so stop() does try to signal it.
    launcher = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)", "grenslan.workers.confine", start_new_session=True
    )
    refused: list[int] = []

    def refuse(group: int, number: int) -> None:
        refused.append(number)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", refuse)
    monkeypatch.setattr(worker_module, "STOP_GRACE_SECONDS", 0.5)
    worker = stopped_worker(tmp_path)
    worker._process = launcher
    worker.process_group = launcher.pid
    stopping = asyncio.ensure_future(worker.stop())
    await asyncio.sleep(0.2)
    with contextlib.suppress(ProcessLookupError):
        os.kill(launcher.pid, signal.SIGKILL)  # what the refused signal would have done
    try:
        await asyncio.wait_for(stopping, 20)
    finally:
        if launcher.returncode is None:
            launcher.kill()
            await launcher.wait()
    assert signal.SIGTERM in refused
    assert not worker.directory.exists()
    assert worker.process_group is None
