"""A browser worker's start gives up within its startup timeout, whichever step hangs.

Building the browser's trust store runs before the browser exists, and the
controller host's ``hello`` ends the start; each is bounded by what is left of
``startup_timeout_s``, a hung ``certutil`` is killed, and a host that sends no
``hello`` in this protocol's version fails the start. These tests need no
browser: stand-ins take the place of the real steps.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from outbound_fixtures import StaticResolver

from grenslan.browser import worker as worker_module
from grenslan.browser.protocol import PROTOCOL_VERSION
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
    # Extra arguments after ``-c`` code only reach its sys.argv, so this stand-in takes certutil's and hangs.
    monkeypatch.setattr(worker_module, "CERTUTIL", (sys.executable, "-c", "import time; time.sleep(3600)", marker))
    browsers = tmp_path / "browsers"
    browsers.mkdir()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    # A stand-in for the headless shell, which this host does not install; the start ends before it runs.
    shell = browsers / "chromium-headless-shell"
    shell.write_bytes(b"")
    monkeypatch.setattr(worker_module, "DEFAULT_EXECUTABLE", shell)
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


async def answering(worker: BrowserWorker, frames: list[bytes]) -> asyncio.Server:
    """A stand-in controller host on the worker's ``control.sock`` that sends ``frames`` and then waits."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        for frame in frames:
            writer.write(frame)
        await writer.drain()
        await reader.read()

    worker.directory.mkdir()
    return await asyncio.start_unix_server(serve, str(worker.directory / "control.sock"))


def framed(message: dict[str, Any]) -> bytes:
    data = json.dumps(message).encode()
    return len(data).to_bytes(4, "big") + data


@pytest.mark.parametrize(
    "frames",
    [
        [],
        [framed({"kind": "hello", "version": PROTOCOL_VERSION + 1, "browser_version": "131.0.0.0"})],
        [framed({"kind": "hello", "version": PROTOCOL_VERSION, "browser_version": "x" * 65})],
        [framed({"kind": "reply", "version": PROTOCOL_VERSION, "browser_version": "131.0.0.0"})],
        [b"\xff\xff\xff\xff"],
    ],
)
async def test_start_fails_closed_when_hello_is_missing_or_of_another_version(frames: list[bytes]) -> None:
    # A short parent keeps the socket's path within the kernel's limit.
    parent = Path(tempfile.mkdtemp(prefix="gw-"))
    try:
        worker = BrowserWorker(
            WorkerSettings(trust_anchors=(), runtime_parent=parent, startup_timeout_s=1),
            POLICY,
            resolver=StaticResolver({}),
        )
        server = await answering(worker, frames)
        started = time.monotonic()
        async with server:
            with pytest.raises(BrowserWorkerUnavailable, match=r"hello|protocol version"):
                await worker._connect(time.monotonic() + 0.5)
        assert time.monotonic() - started < 3
    finally:
        shutil.rmtree(parent, ignore_errors=True)


async def test_a_hello_in_this_version_is_the_connection() -> None:
    parent = Path(tempfile.mkdtemp(prefix="gw-"))
    try:
        worker = BrowserWorker(
            WorkerSettings(trust_anchors=(), runtime_parent=parent, startup_timeout_s=1),
            POLICY,
            resolver=StaticResolver({}),
        )
        hello = framed({"kind": "hello", "version": PROTOCOL_VERSION, "browser_version": "131.0.0.0"})
        async with await answering(worker, [hello]):
            connection = await worker._connect(time.monotonic() + 5)
            assert connection.browser_version == "131.0.0.0"
            connection.writer.close()
    finally:
        shutil.rmtree(parent, ignore_errors=True)
