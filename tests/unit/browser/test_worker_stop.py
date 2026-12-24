"""Stopping a browser worker signals only process groups that still belong to it.

A process group ID is free for reuse once its last member has been reaped,
and a command line proves nothing about whose process it is. ``stop()``
therefore signals the launcher's group only while the launcher is unreaped,
and the browser's group only while a running member of it is in the worker's
PID namespace, and finishes its cleanup even if a signal is refused. These
tests need no browser: they stand in short-lived processes for the worker's.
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
from grenslan.browser.sandbox import BROWSER_EXECUTABLE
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


async def foreign_worker_process() -> asyncio.subprocess.Process:
    """A live process in a session of its own whose command line carries a browser worker's markers."""
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        "grenslan.workers.confine",
        BROWSER_EXECUTABLE,
        start_new_session=True,
    )


class ReapedLauncher:
    """A launcher that has exited and been reaped, whose PID now belongs to ``pid``'s process."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode = 0

    async def wait(self) -> int:
        return self.returncode

    def kill(self) -> None:
        raise AssertionError("a reaped launcher was killed")


async def test_stop_never_signals_a_reaped_launcher_s_reused_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda group, number: signals.append((group, number)))
    monkeypatch.setattr(worker_module, "STOP_GRACE_SECONDS", 0.3)
    foreign = await foreign_worker_process()
    try:
        worker = stopped_worker(tmp_path)
        worker._process = ReapedLauncher(foreign.pid)  # type: ignore[assignment]
        worker.process_group = foreign.pid
        await worker.stop()
        assert signals == []
        assert foreign.returncode is None
    finally:
        foreign.kill()
        await foreign.wait()


async def test_stop_never_signals_a_browser_group_outside_the_worker_s_pid_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda group, number: signals.append((group, number)))
    monkeypatch.setattr(worker_module, "STOP_GRACE_SECONDS", 0.3)
    foreign = await foreign_worker_process()
    try:
        worker = stopped_worker(tmp_path)
        worker._process = await exited_session()
        worker.browser_process_group = foreign.pid
        worker.pid_namespace = "pid:[1]"  # not the namespace the foreign process runs in
        assert os.readlink(f"/proc/{foreign.pid}/ns/pid") != worker.pid_namespace
        await worker.stop()
        assert signals == []
        assert foreign.returncode is None
    finally:
        foreign.kill()
        await foreign.wait()


async def test_stop_signals_a_browser_group_inside_the_worker_s_pid_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda group, number: signals.append((group, number)))
    monkeypatch.setattr(worker_module, "STOP_GRACE_SECONDS", 0.3)
    member = await foreign_worker_process()
    try:
        worker = stopped_worker(tmp_path)
        worker._process = await exited_session()
        worker.browser_process_group = member.pid
        worker.pid_namespace = os.readlink(f"/proc/{member.pid}/ns/pid")
        await worker.stop()
        assert (member.pid, signal.SIGTERM) in signals
        assert (member.pid, signal.SIGKILL) in signals
    finally:
        member.kill()
        await member.wait()


async def test_stop_after_a_failed_start_never_looks_up_a_reaped_launcher_s_reused_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Start failed before the namespace and the browser's group were recorded, and the launcher has
    # been reaped. Its PID now belongs to another worker's launcher, whose namespace and browser group
    # a lookup by that PID would return.
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda group, number: signals.append((group, number)))
    monkeypatch.setattr(worker_module, "STOP_GRACE_SECONDS", 0.3)
    other = await foreign_worker_process()
    try:
        other_namespace = os.readlink(f"/proc/{other.pid}/ns/pid")
        monkeypatch.setattr(
            worker_module, "_children_pid_namespace", lambda pid: other_namespace if pid == other.pid else None
        )
        monkeypatch.setattr(worker_module, "browser_group", lambda pid: other.pid if pid == other.pid else None)
        worker = stopped_worker(tmp_path)
        worker._process = ReapedLauncher(other.pid)  # type: ignore[assignment]
        await worker.stop()
        assert signals == []
        assert other.returncode is None
    finally:
        other.kill()
        await other.wait()
