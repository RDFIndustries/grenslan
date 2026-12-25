"""The confined browser worker, started for real (RETRIEVAL-VALIDATION §5, gates R-G14 and R-G15).

These tests need the pinned headless browser and run only in the browser
test image (``scripts/browser-gates.sh``). Each worker test runs in a private
user and network namespace whose loopback carries the addresses below, so
nothing leaves the host:

- ``allowed.test`` at 9.9.9.10, an HTTPS fixture on port 8443 listed in the
  worker's scope, with a certificate from a test CA the worker trusts;
- 10.0.0.5, a private address nothing in the scope admits.

Chromium refuses a sandboxed launch as user 0, and the namespace maps the
test to user 0 so it can configure its interfaces. After that the body moves
into a nested user namespace that maps the test's own user back, so the
worker runs as an ordinary user, as in the service.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from netns_fixtures import run_in_namespace
from outbound_fixtures import FixtureServer, StaticResolver, fixture_server
from playwright.async_api import Browser, Error, async_playwright

from grenslan import temp_directories
from grenslan.browser import worker as worker_module
from grenslan.browser.sandbox import BROWSER_EXECUTABLE, ProcessInfo, read_processes, sandbox_problems
from grenslan.browser.worker import (
    LAUNCH_SERVER,
    BrowserWorker,
    BrowserWorkerUnavailable,
    WorkerSettings,
    playwright_driver,
)
from grenslan.network.policy import NetworkPolicy

from browser_fixtures import HostedWorker, as_test_user, live_browsers
from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.browser

ALLOWED, FORBIDDEN = "9.9.9.10", "10.0.0.5"
ADDRESSES = [FORBIDDEN, ALLOWED]
PORT = 8443
PAGE_URL = f"https://allowed.test:{PORT}/"
# The empty icon keeps the browser from asking the server for a favicon, so that the page is its only request.
PAGE = (
    b"<!doctype html><link rel=icon href=data:,><title>waiting</title><script>document.title = 'script ran';</script>"
)
LAB_SECONDS = 180.0
SCRATCH = (Path("/tmp"), Path("/dev/shm"))  # noqa: S108 - only listed, never written

POLICY = NetworkPolicy.from_scope(
    {
        "destinations": [{"scheme": "https", "host": "allowed.test", "port": PORT}],
        "public_web": False,
        "allow_outbound_http": False,
    },
    retrieval=True,
)


@dataclass
class Lab:
    work: Path
    tls: TlsMaterial
    server: FixtureServer
    resolver: StaticResolver

    def worker(self, **overrides: Any) -> HostedWorker:
        settings = WorkerSettings(trust_anchors=(self.tls.ca_file,), **overrides)
        return HostedWorker(settings, POLICY, resolver=self.resolver)


def in_lab[T](scenario: Callable[[Lab], Coroutine[Any, Any, T]]) -> T:
    """Run ``scenario`` with a permitted HTTPS fixture, in a private namespace, as the test's own user."""
    uid, gid = os.getuid(), os.getgid()

    def body() -> T:
        as_test_user(uid, gid)
        with tempfile.TemporaryDirectory(prefix="grenslan-worker-test-") as work:
            tls = make_tls_material(Path(work), hostnames=("allowed.test",), ip_addresses=())
            with fixture_server(tls, host=ALLOWED, port=PORT) as server:
                server.routes.responses["/"] = (200, [("Content-Type", "text/html")], PAGE)
                lab = Lab(Path(work), tls, server, StaticResolver({"allowed.test": [ALLOWED]}))
                return asyncio.run(scenario(lab))

    return run_in_namespace(ADDRESSES, body, timeout=LAB_SECONDS)


def scratch_entries() -> frozenset[str]:
    """Every entry directly under /tmp and /dev/shm, where a browser would leave temporary files."""
    return frozenset(str(entry) for place in SCRATCH for entry in place.iterdir())


def live_members(group: int) -> list[int]:
    """PIDs in process group ``group`` that are not zombies (an orphan stays a zombie under a non-reaping PID 1)."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        state, _, pgrp = stat.rsplit(")", 1)[1].split()[:3]
        if int(pgrp) == group and state != "Z":
            found.append(int(entry.name))
    return found


def wait_until_gone(group: int, seconds: float = 10) -> list[int]:
    deadline = time.monotonic() + seconds
    while (members := live_members(group)) and time.monotonic() < deadline:
        time.sleep(0.1)
    return members


def cleanliness(groups: list[int], directory: Path, baseline: frozenset[str]) -> dict[str, Any]:
    return {
        "group_members": [pid for group in groups for pid in wait_until_gone(group)],
        "browsers_left": live_browsers(),
        "scratch_left": sorted(scratch_entries() - baseline),
        "directory_left": directory.exists(),
    }


CLEAN = {"group_members": [], "browsers_left": [], "scratch_left": [], "directory_left": False}


def worker_groups(worker: BrowserWorker) -> list[int]:
    """The launcher's and the browser's process groups."""
    groups = [worker.process_group, worker.browser_process_group]
    assert None not in groups, groups
    return [group for group in groups if group is not None]


def processes_with(secret: bytes) -> list[str]:
    """``/proc/<pid>/{cmdline,environ}`` files, of those this test may read, that contain ``secret``."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        for name in ("cmdline", "environ"):
            try:
                if secret in (entry / name).read_bytes():
                    found.append(f"{entry.name}/{name}")
            except OSError:
                continue
    return found


def established_clients(pid: int, port: int) -> int:
    """Established TCP connections to ``127.0.0.1:port`` in the network namespace of ``pid``."""
    count = 0
    for line in Path(f"/proc/{pid}/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        local_port = int(fields[1].rsplit(":", 1)[1], 16)
        if local_port == port and fields[3] == "01":
            count += 1
    return count


def control_port(worker: BrowserWorker) -> int:
    arguments = worker.confinement_arguments()
    return int(arguments[arguments.index("--control-port") + 1])


def browser_process(group: int) -> ProcessInfo:
    browsers = [process for process in read_processes(group) if process.kind == "browser"]
    assert len(browsers) == 1, browsers
    return browsers[0]


async def sandbox_evidence(group: int, seconds: float = 10) -> tuple[list[ProcessInfo], list[str]]:
    deadline = time.monotonic() + seconds
    while True:
        processes = read_processes(group)
        problems = sandbox_problems(processes)
        if not problems or time.monotonic() > deadline:
            return processes, problems
        await asyncio.sleep(0.2)


@pytest.mark.gate("R-G14")
def test_worker_loads_a_permitted_page() -> None:
    """A confined worker loads a permitted HTTPS page through its proxy and runs the page's script."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with lab.worker() as browser:
            page = await browser.new_page()
            response = await page.goto(PAGE_URL)
            title = await page.title()
            status = response.status if response is not None else None
            await page.close()
        return {"status": status, "title": title, "paths": [seen.path for seen in lab.server.routes.seen]}

    assert in_lab(scenario) == {"status": 200, "title": "script ran", "paths": ["/"]}


@pytest.mark.gate("R-G15")
def test_worker_is_sandboxed_and_has_no_no_sandbox_flag() -> None:
    """Every renderer has Chromium's own seccomp filter and PID namespace, and no process has --no-sandbox."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker()
        async with worker as browser:
            launcher, group = worker_groups(worker)
            page = await browser.new_page()
            await page.goto(PAGE_URL)
            processes, problems = await sandbox_evidence(group)
            flagged = []
            for pid in live_members(launcher) + live_members(group):
                try:
                    if b"--no-sandbox" in Path(f"/proc/{pid}/cmdline").read_bytes():
                        flagged.append(pid)
                except OSError:
                    continue
            await page.close()
        return {
            "problems": problems,
            "renderers": sum(process.kind == "renderer" for process in processes),
            "flagged": flagged,
        }

    result = in_lab(scenario)
    assert result["problems"] == []
    assert result["renderers"] >= 1
    assert result["flagged"] == []


@pytest.mark.gate("R-G15")
def test_launch_options_appear_in_no_command_line() -> None:
    """The browser server's secret WebSocket path is in no readable process command line or environment."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker()
        async with worker as browser:
            page = await browser.new_page()
            await page.goto(PAGE_URL)
            secret = worker._ws_path.encode()
            found = processes_with(secret)
            await page.close()
        return {"secret_length": len(secret), "found": found}

    result = in_lab(scenario)
    assert result["secret_length"] > 32
    assert result["found"] == []


@pytest.mark.gate("R-G15")
def test_control_channel_refuses_a_client_without_the_credential() -> None:
    """A client on the control socket with a guessed WebSocket path is refused; the worker's client is the only one."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker()
        async with worker as browser:
            browser_pid = browser_process(worker_groups(worker)[1]).pid
            port = control_port(worker)
            before = established_clients(browser_pid, port)
            refused: str | None = None
            async with async_playwright() as playwright:
                url = f"ws+unix://{worker.directory / 'control.sock'}:/guessed-path"
                try:
                    intruder = await playwright.chromium.connect(url, timeout=10_000)
                except Error as error:
                    refused = str(error).splitlines()[0]
                else:
                    await intruder.close()
            deadline = time.monotonic() + 5
            while (after := established_clients(browser_pid, port)) != before and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            page = await browser.new_page()
            await page.goto(PAGE_URL)
            still_works = await page.title() == "script ran"
            await page.close()
        return {"before": before, "after": after, "refused": refused, "still_works": still_works}

    result = in_lab(scenario)
    assert result["refused"] is not None, "a client with a guessed path was able to connect"
    assert result["before"] == 1
    assert result["after"] == 1
    assert result["still_works"] is True


@pytest.mark.gate("R-G15")
def test_launch_server_refuses_chromium_sandbox_false() -> None:
    """launch_server.js exits 64 and starts no browser when chromiumSandbox is false."""
    driver = playwright_driver()
    completed = subprocess.run(  # noqa: S603 - fixed arguments
        [str(driver / "node"), str(LAUNCH_SERVER)],
        input=json.dumps({"chromiumSandbox": False, "headless": True}),
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PLAYWRIGHT_DRIVER_PACKAGE": str(driver / "package")},
        check=False,
    )
    browsers = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and BROWSER_EXECUTABLE.encode() in (entry / "cmdline").read_bytes():
                browsers.append(int(entry.name))
        except OSError:
            continue
    assert completed.returncode == 64, completed.stderr
    assert "chromiumSandbox" in completed.stderr
    assert browsers == []


@pytest.mark.gate("R-G15")
def test_stop_leaves_no_process_and_no_files() -> None:
    """After stop no process of the worker runs and nothing new is left in /tmp or /dev/shm."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        baseline = scratch_entries()
        worker = lab.worker()
        async with worker as browser:
            groups = worker_groups(worker)
            page = await browser.new_page()
            await page.goto(PAGE_URL)
            await page.close()
        left = [worker.process_group, worker.browser_process_group]
        return {"cleanliness": cleanliness(groups, worker.directory, baseline), "left": left}

    result = in_lab(scenario)
    assert result["cleanliness"] == CLEAN
    assert result["left"] == [None, None]


@pytest.mark.gate("R-G15")
@pytest.mark.parametrize("killed", ["browser", "launcher", "both"])
def test_stop_after_browser_crash_is_clean(killed: str) -> None:
    """When the worker's processes are killed from outside, stop still returns, twice, and leaves nothing.

    Killing only the launcher's group leaves the browser orphaned in its own group, which stop must still end.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        baseline = scratch_entries()
        worker = lab.worker()
        await worker.start()
        browser = worker.browser
        launcher, group = worker_groups(worker)
        targets = {"browser": [group], "launcher": [launcher], "both": [launcher, group]}[killed]
        for target in targets:
            os.killpg(target, signal.SIGKILL)
        started = time.monotonic()
        await worker.stop()
        await worker.stop()
        return {
            "stop_seconds": time.monotonic() - started,
            "connected": browser.is_connected(),
            "cleanliness": cleanliness([launcher, group], worker.directory, baseline),
        }

    result = in_lab(scenario)
    assert result["cleanliness"] == CLEAN
    assert result["connected"] is False
    assert result["stop_seconds"] < 20


@pytest.mark.gate("R-G15")
def test_no_renderer_within_startup_timeout_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """If no sandboxed renderer can be seen before the startup timeout, start fails and leaves nothing."""
    groups: list[int] = []

    def browser_only(group: int, **options: Any) -> list[ProcessInfo]:
        groups.append(group)
        return [process for process in read_processes(group, **options) if process.kind == "browser"]

    monkeypatch.setattr(worker_module, "read_processes", browser_only)

    async def scenario(lab: Lab) -> dict[str, Any]:
        baseline = scratch_entries()
        worker = lab.worker(startup_timeout_s=20)
        failure: str | None = None
        try:
            await worker.start()
        except BrowserWorkerUnavailable as error:
            failure = str(error)
        else:
            await worker.stop()
        return {
            "failure": failure,
            "checked": bool(groups),
            "cleanliness": cleanliness(groups[:1], worker.directory, baseline),
        }

    result = in_lab(scenario)
    assert result["failure"] is not None
    assert "no renderer process" in result["failure"]
    assert result["checked"] is True
    assert result["cleanliness"] == CLEAN


@pytest.mark.gate("R-G15")
def test_confinement_failure_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """When the launcher cannot build the confinement (status 70), start fails, nothing runs and nothing is left."""
    original = BrowserWorker.confinement_arguments

    def with_missing_bind(self: BrowserWorker) -> list[str]:
        return [*original(self), "--bind-ro", "/nonexistent-grenslan-path"]

    monkeypatch.setattr(BrowserWorker, "confinement_arguments", with_missing_bind)

    async def scenario(lab: Lab) -> dict[str, Any]:
        baseline = scratch_entries()
        worker = lab.worker()
        failure: str | None = None
        try:
            await worker.start()
        except BrowserWorkerUnavailable as error:
            failure = str(error)
        else:
            await worker.stop()
        return {"failure": failure, "cleanliness": cleanliness([], worker.directory, baseline)}

    result = in_lab(scenario)
    assert result["failure"] is not None
    assert result["failure"].startswith("confinement unavailable: ")
    assert "/nonexistent-grenslan-path" in result["failure"]
    assert result["cleanliness"] == CLEAN


@pytest.mark.gate("R-G15")
def test_canceled_worker_still_cleans_up() -> None:
    """Canceling the task that holds a worker, even twice while it stops, leaves no process and no files."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        baseline = scratch_entries()
        worker = lab.worker()
        started = asyncio.Event()

        async def hold() -> None:
            async with worker:
                started.set()
                await asyncio.sleep(3600)

        holder = asyncio.ensure_future(hold())
        await asyncio.wait_for(started.wait(), 60)
        groups = worker_groups(worker)
        holder.cancel()
        await asyncio.sleep(0.05)
        holder.cancel()  # a second cancellation arrives while the worker is stopping
        canceled = False
        try:
            await asyncio.wait_for(holder, 60)
        except asyncio.CancelledError:
            canceled = True
        return {"cancelled": canceled, "cleanliness": cleanliness(groups, worker.directory, baseline)}

    result = in_lab(scenario)
    assert result["cancelled"] is True
    assert result["cleanliness"] == CLEAN


@pytest.mark.gate("R-G15")
def test_page_that_never_opens_fails_within_the_startup_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the self-test's page never opens, start fails once the startup timeout passes and leaves nothing.

    The page is opened by the controller host, here the one in the test process; the confined host's is bounded
    the same way, by the wait for its ready line."""

    async def never(self: Browser, **_: Any) -> Any:
        await asyncio.sleep(3600)

    monkeypatch.setattr(Browser, "new_page", never)

    async def scenario(lab: Lab) -> dict[str, Any]:
        baseline = scratch_entries()
        worker = lab.worker(startup_timeout_s=15)
        failure: str | None = None
        began = time.monotonic()
        try:
            await asyncio.wait_for(worker.start(), 60)
        except BrowserWorkerUnavailable as error:
            failure = str(error)
        except TimeoutError:
            failure = None
            await worker.stop()
        return {
            "failure": failure,
            "seconds": time.monotonic() - began,
            "cleanliness": cleanliness([], worker.directory, baseline),
        }

    result = in_lab(scenario)
    assert result["failure"] is not None, "start() did not give up on a page that never opened"
    assert result["seconds"] < 15 + 10
    assert result["cleanliness"] == CLEAN


@pytest.mark.gate("R-G15")
def test_rlimit_and_heap_flag_reach_the_browser() -> None:
    """The browser process runs with the 2 GiB data-segment limit and the 512 MiB JavaScript heap flag."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        worker = lab.worker()
        async with worker:
            pid = browser_process(worker_groups(worker)[1]).pid
            limits = Path(f"/proc/{pid}/limits").read_text().splitlines()
            arguments = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        data = next(line for line in limits if line.startswith("Max data size"))
        return {"data": data.split()[3:5], "heap_flag": b"--js-flags=--max-old-space-size=512" in arguments}

    assert in_lab(scenario) == {"data": ["2147483648", "2147483648"], "heap_flag": True}


def running_with(marker: bytes) -> list[int]:
    """PIDs of running (not zombie) processes whose command line contains ``marker``."""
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


def namespace_members(namespace: str) -> list[int]:
    """PIDs of running processes whose PID namespace is ``namespace`` (a ``pid:[inode]`` link)."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if not entry.name.isdigit() or os.readlink(entry / "ns" / "pid") != namespace:
                continue
            if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                found.append(int(entry.name))
        except OSError:
            continue
    return found


VIEW = """
import json, os
pids = sorted(int(name) for name in os.listdir("/proc") if name.isdigit())
lines = []
for pid in pids:
    try:
        lines.append(open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\\0", b" ").decode(errors="replace"))
    except OSError:
        pass
print(json.dumps({"pid": os.getpid(), "pids": pids, "lines": lines}))
"""


@pytest.mark.gate("R-G15")
def test_worker_view_has_no_outside_processes() -> None:
    """Inside a worker's view, /proc shows neither the service's processes nor another worker's."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        async with lab.worker() as browser:
            page = await browser.new_page()
            await page.goto(PAGE_URL)
            other_browsers = live_browsers()
            probe = lab.worker()
            probe.create_directory()
            try:
                command = [sys.executable, "-m", "grenslan.workers.confine", *probe.confinement_arguments()]
                command += ["--", sys.executable, "-c", VIEW]
                completed = await asyncio.to_thread(
                    subprocess.run, command, capture_output=True, text=True, timeout=60, check=False
                )
            finally:
                temp_directories.remove(probe.directory)
            await page.close()
        assert completed.returncode == 0, completed.stderr
        view = json.loads(completed.stdout)
        outside = [BROWSER_EXECUTABLE, LAUNCH_SERVER.name, "pytest"]
        return {
            "other_browsers": bool(other_browsers),
            "pids": view["pids"] == sorted({1, view["pid"]}),
            "seen": [line for line in view["lines"] if any(name in line for name in outside)],
        }

    assert in_lab(scenario) == {"other_browsers": True, "pids": True, "seen": []}


DETACHING_SERVER = """
'use strict';
// Starts a process in a session of its own, outside every group the worker signals, then the real server.
const {{ spawn }} = require('child_process');
const options = {{ detached: true, stdio: 'ignore' }};
spawn(process.execPath, ['-e', 'setTimeout(() => {{}}, 600000)', {marker}], options).unref();
require({server});
"""


@pytest.mark.gate("R-G15")
def test_stop_kills_a_browser_descendant_that_left_its_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process inside the worker that left every signaled process group still ends with stop()."""
    marker = f"grenslan-detached-{secrets.token_hex(8)}"

    async def scenario(lab: Lab) -> dict[str, Any]:
        wrapper = lab.work / "detaching" / LAUNCH_SERVER.name
        wrapper.parent.mkdir()
        wrapper.write_text(DETACHING_SERVER.format(marker=json.dumps(marker), server=json.dumps(str(LAUNCH_SERVER))))
        monkeypatch.setattr(worker_module, "LAUNCH_SERVER", wrapper)
        worker = lab.worker()
        async with worker:
            groups = worker_groups(worker)
            namespace = os.readlink(f"/proc/{groups[0]}/ns/pid_for_children")
            deadline = time.monotonic() + 10
            while not (detached := running_with(marker.encode())) and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            assert len(detached) == 1, detached
            left_groups = os.getpgid(detached[0]) not in groups
        try:
            return {
                "left_groups": left_groups,
                "own_namespace": namespace != os.readlink("/proc/self/ns/pid"),
                "detached_running": running_with(marker.encode()),
                "in_namespace": namespace_members(namespace),
            }
        finally:
            for pid in running_with(marker.encode()):
                os.kill(pid, signal.SIGKILL)

    result = in_lab(scenario)
    assert result == {"left_groups": True, "own_namespace": True, "detached_running": [], "in_namespace": []}


FILL_PAGE = b"""<!doctype html><title>fill</title><a id="save" download="large.bin">save</a><script>
function randomBlob(mebibytes) {
  const piece = new Uint8Array(65536);
  const parts = [];
  for (let i = 0; i < mebibytes * 16; i++) { crypto.getRandomValues(piece); parts.push(new Uint8Array(piece)); }
  return new Blob(parts);
}
window.fill = async (chunks) => {
  const db = await new Promise((done, fail) => {
    const request = indexedDB.open('fill', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('chunks');
    request.onsuccess = () => done(request.result);
    request.onerror = () => fail(request.error);
  });
  let written = 0;
  try {
    for (let i = 0; i < chunks; i++) {
      await new Promise((done, fail) => {
        const transaction = db.transaction('chunks', 'readwrite');
        transaction.objectStore('chunks').put(randomBlob(1), i);
        transaction.oncomplete = done;
        transaction.onerror = () => fail(transaction.error);
        transaction.onabort = () => fail(transaction.error);
      });
      written++;
    }
    return {written, error: null};
  } catch (error) {
    return {written, error: String(error && error.name)};
  }
};
window.save = (mebibytes) => {
  const link = document.getElementById('save');
  link.href = URL.createObjectURL(randomBlob(mebibytes));
  link.click();
};
</script>"""


def outer_bytes(directory: Path) -> int:
    """Bytes in regular files under ``directory`` as the service sees it, outside the worker's mounts."""
    total = 0
    for root, _, files in os.walk(directory):
        for name in files:
            with contextlib.suppress(OSError):
                status = os.lstat(Path(root) / name)
                if stat.S_ISREG(status.st_mode):
                    total += status.st_size
    return total


def outer_entries(directory: Path) -> dict[str, list[str]]:
    """What the service sees under the worker's home, tmp and downloads directories."""
    return {
        name: sorted(str(path.relative_to(directory)) for path in (directory / name).rglob("*"))
        for name in ("home", "tmp", "downloads")
    }


@pytest.mark.gate("R-G15")
def test_page_data_stays_in_the_worker_s_sized_memory_directories() -> None:
    """A page's IndexedDB data never grows the worker's directory; a download reaches only its downloads directory.

    Neither the page data nor anything else reaches the worker's directory outside ``downloads/``. The
    download completes into the disk-backed ``downloads/``; the worker then still loads a page. A
    page-generated download passes through Chromium's blob storage in the memory-backed ``tmp/``, so it
    is kept below that directory's cap.
    """
    cap = 32 * 1024**2
    download_mebibytes = 8

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab.server.routes.responses["/fill"] = (200, [("Content-Type", "text/html")], FILL_PAGE)
        worker = lab.worker(local_data_bytes=cap)
        async with worker as browser:
            before = outer_bytes(worker.directory)
            page = await browser.new_page(accept_downloads=True)
            await page.goto(f"https://allowed.test:{PORT}/fill")
            stored = await asyncio.wait_for(page.evaluate("window.fill(64)"), 120)
            async with page.expect_download(timeout=60_000) as started:
                await page.evaluate(f"window.save({download_mebibytes})")
            download = await started.value
            failure = await asyncio.wait_for(download.failure(), 120)
            entries = outer_entries(worker.directory)
            downloaded = outer_bytes(worker.downloads_directory)
            grown = outer_bytes(worker.directory) - downloaded - before
            await page.close()
            page = await browser.new_page()
            await page.goto(PAGE_URL)
            usable = await page.title() == "script ran"
            await page.close()
        return {
            "stored": stored,
            "failure": failure,
            "grown": grown,
            "downloaded": downloaded,
            "entries": entries,
            "usable": usable,
        }

    result = in_lab(scenario)
    assert result["stored"]["written"] >= 1, result["stored"]
    assert result["failure"] is None, result
    assert result["downloaded"] == download_mebibytes * 1024**2, result
    assert len(result["entries"]["downloads"]) == 1, result
    assert result["grown"] <= 64 * 1024, result
    home = result["entries"]["home"]
    assert home[:2] == ["home/.pki", "home/.pki/nssdb"], home
    assert all(entry.startswith("home/.pki/nssdb/") for entry in home[2:]), home
    assert result["entries"]["tmp"] == []
    assert result["usable"] is True
