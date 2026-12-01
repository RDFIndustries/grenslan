"""A browser worker's start gives up within its startup timeout, whichever step hangs.

Building the browser's trust store and starting Playwright's client run
before the browser exists; each is bounded by what is left of
``startup_timeout_s``, and a hung ``certutil`` is killed. These tests need no
browser: stand-ins hang in place of the real steps.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from outbound_fixtures import StaticResolver

from grenslan.browser import worker as worker_module
from grenslan.browser.worker import BrowserWorker, BrowserWorkerUnavailable, WorkerSettings
from grenslan.network.policy import NetworkPolicy

pytestmark = pytest.mark.gate("R-G15")

POLICY = NetworkPolicy.from_scope(
    {"destinations": [], "public_web": False, "allow_outbound_http": False}, retrieval=True
)


def running_with(marker: bytes) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if not entry.name.isdigit() or marker not in (entry / "cmdline").read_bytes():
                continue
            if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                found.append(int(entry.name))
        except OSError:
            continue
    return found


async def test_a_hanging_certutil_fails_the_start_within_the_startup_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = f"grenslan-hanging-certutil-{secrets.token_hex(8)}"
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir()
    certutil = stand_ins / "certutil"
    certutil.write_text(f"#!/bin/sh\nexec {sys.executable} -c 'import time; time.sleep(3600)' {marker}\n")
    certutil.chmod(0o755)
    browsers = tmp_path / "browsers"
    browsers.mkdir()
    monkeypatch.setenv("PATH", f"{stand_ins}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    worker = BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path, startup_timeout_s=1),
        POLICY,
        resolver=StaticResolver({}),
    )
    started = time.monotonic()
    with pytest.raises(BrowserWorkerUnavailable, match="trust store"):
        await asyncio.wait_for(worker.start(), 30)
    assert time.monotonic() - started < 5
    deadline = time.monotonic() + 5
    while running_with(marker.encode()) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert running_with(marker.encode()) == []
    assert not worker.directory.exists()


class HangingPlaywright:
    async def start(self) -> Any:
        await asyncio.sleep(3600)


async def test_a_hanging_playwright_start_fails_within_the_remaining_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_module, "async_playwright", HangingPlaywright)
    worker = BrowserWorker(
        WorkerSettings(trust_anchors=(), runtime_parent=tmp_path, startup_timeout_s=1),
        POLICY,
        resolver=StaticResolver({}),
    )
    started = time.monotonic()
    with pytest.raises(BrowserWorkerUnavailable, match="Playwright"):
        await asyncio.wait_for(worker._start_playwright(time.monotonic() + 0.5), 30)
    assert time.monotonic() - started < 3
