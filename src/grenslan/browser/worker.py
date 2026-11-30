"""One confined headless browser, started, checked and stopped (RETRIEVAL-VALIDATION §5).

A worker owns a private directory, an egress proxy and one Chromium browser
server:

- The directory (``grenslan-browser-<worker id>``, mode 0700) holds the
  browser's ``home/`` with a fresh NSS store trusting only the configured
  anchors, ``downloads/``, ``tmp/`` and the egress and control sockets.
- A ``BrowserEgressProxy`` with the worker's own scope, tunnel limit and byte
  budget listens on ``egress.sock``. It is the browser's only way out.
- ``python -m grenslan.workers.confine`` runs Playwright's Node with
  ``launch_server.js`` in new user, network, mount and PID namespaces with a
  private, mostly read-only root whose ``/proc`` lists only the worker's own
  processes. Inside, ``127.0.0.1:3128`` relays to the proxy; the launcher's
  owner-only ``control.sock`` relays to the browser server's port inside, and
  nothing else is accepted inbound.
- The launch options travel on standard input, so the server's random
  WebSocket path appears in no command line or environment. Playwright
  connects to ``ws+unix://<control.sock>:<path>``; a client without the path
  is refused. No TCP listener exists outside the namespaces.

Starting fails closed. If the launcher cannot confine the process (status 70),
the server reports a launch error, or a sandboxed renderer cannot be seen in
``/proc`` within the startup timeout, the worker is stopped and
``BrowserWorkerUnavailable`` is raised; there is no unconfined or unsandboxed
fallback. Stopping closes the connection, signals the launcher's process
group and the browser's (Playwright starts Chromium in a group of its own),
waits until no process is left in the worker's PID namespace, stops the
proxy and removes the directory. The launcher's group holds the namespace's
init, and when the init dies the kernel kills every process in the
namespace, so a process that left both groups ends too.

The navigation timeout and screenshot cap are carried in ``WorkerSettings``
for the code that drives pages to apply; the worker itself enforces the
data-segment limit and the JavaScript heap flag.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import secrets
import shutil
import signal
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

import anyio
from playwright.async_api import Browser, Playwright, async_playwright

from grenslan.browser.sandbox import BROWSER_EXECUTABLE, browser_group, read_processes, sandbox_problems
from grenslan.network.backend import Resolver
from grenslan.network.browser_proxy import BrowserEgressProxy
from grenslan.network.policy import NetworkPolicy
from grenslan.workers.confine import ETC_ALLOWLIST, NAMESPACE_UNAVAILABLE

logger = logging.getLogger(__name__)

LAUNCH_SERVER = Path(__file__).with_name("launch_server.js")
# Command-line fragments of the processes a worker starts: the launcher, the browser server and the browser.
_WORKER_MARKERS = (b"grenslan.workers.confine", LAUNCH_SERVER.name.encode(), BROWSER_EXECUTABLE.encode())
RELAY_PORT = 3128
CONTROL_PORT_RANGE = (20000, 60000)
STOP_GRACE_SECONDS = 5.0
CLOSE_SECONDS = 5.0
# Upper bound for a whole stop(): two closes, two grace periods and the task cleanup.
STOP_SECONDS = 2 * CLOSE_SECONDS + 2 * STOP_GRACE_SECONDS + 10
SANDBOX_POLL_SECONDS = 0.2
DIAGNOSTIC_BYTES = 2000


class BrowserWorkerUnavailable(Exception):
    """The browser worker could not be started confined and sandboxed; the reason is the message."""


@dataclass(frozen=True)
class WorkerSettings:
    """Limits and trust for one worker. ``runtime_parent`` defaults to the system temporary directory."""

    trust_anchors: tuple[Path, ...]
    navigation_timeout_s: float = 30
    screenshot_max: tuple[int, int] = (1280, 16384)
    js_heap_mb: int = 512
    rlimit_data: int = 2 * 1024**3
    startup_timeout_s: float = 30
    connect_timeout_s: float = 10
    idle_timeout_s: float = 60
    max_tunnels: int = 64
    max_bytes: int = 256 * 1024**2
    runtime_parent: Path | None = None


def playwright_driver() -> Path:
    """The installed Playwright package's driver directory, holding its ``node`` and ``package``."""
    spec = importlib.util.find_spec("playwright")
    if spec is None or spec.origin is None:
        raise BrowserWorkerUnavailable("Playwright is not installed")
    return Path(spec.origin).parent / "driver"


def _browsers_path() -> Path:
    value = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if not value:
        raise BrowserWorkerUnavailable("PLAYWRIGHT_BROWSERS_PATH is not set")
    path = Path(value)
    if not path.is_dir():
        raise BrowserWorkerUnavailable(f"PLAYWRIGHT_BROWSERS_PATH {path} is not a directory")
    return path


def _tail(data: bytes | bytearray) -> str:
    return bytes(data[-DIAGNOSTIC_BYTES:]).decode("utf-8", "replace").strip()


def _worker_group_alive(group: int) -> bool:
    """Whether ``group`` still has a running member that is one of a browser worker's processes.

    A member counts if it is not a zombie, runs as this user, and runs the
    confinement launcher, the browser server script or the browser. Once a
    group's last member is reaped its ID may be reused by an unrelated
    process, which this check keeps from being signalled.
    """
    uid = str(os.getuid())
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            state, _, pgrp = (entry / "stat").read_text().rsplit(")", 1)[1].split()[:3]
            if pgrp != str(group) or state == "Z":
                continue
            fields = dict(line.split(":", 1) for line in (entry / "status").read_text().splitlines() if ":" in line)
            command = (entry / "cmdline").read_bytes()
        except (OSError, IndexError, ValueError):
            continue
        if fields.get("Uid", "").split()[:1] == [uid] and any(marker in command for marker in _WORKER_MARKERS):
            return True
    return False


def _namespace_alive(namespace: str) -> bool:
    """Whether a running (not zombie) process is in PID namespace ``namespace``, a ``pid:[inode]`` link."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if os.readlink(entry / "ns" / "pid") != namespace:
                continue
            if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                return True
        except (OSError, IndexError):
            continue
    return False


def _children_pid_namespace(launcher: int) -> str | None:
    """The PID namespace the launcher's init runs in, or None if it cannot be read or is not yet a new one."""
    try:
        namespace = os.readlink(f"/proc/{launcher}/ns/pid_for_children")
        own = os.readlink("/proc/self/ns/pid")
    except OSError:
        return None
    return namespace if namespace != own else None


def _signal_group(group: int, number: signal.Signals) -> None:
    """Send ``number`` to ``group`` if it still belongs to a worker; a refused or late signal is logged, not raised."""
    if not _worker_group_alive(group):
        return
    try:
        os.killpg(group, number)
    except ProcessLookupError:
        pass
    except OSError as error:
        logger.warning("could not send %s to process group %d: %s", number.name, group, error.strerror)


class BrowserWorker:
    """One confined Chromium browser server and the Playwright connection to it."""

    def __init__(self, settings: WorkerSettings, policy: NetworkPolicy, *, resolver: Resolver) -> None:
        self._settings = settings
        self.worker_id = secrets.token_hex(8)
        parent = settings.runtime_parent or Path(tempfile.gettempdir())
        self.directory = parent / f"grenslan-browser-{self.worker_id}"
        self.process_group: int | None = None
        self.browser_process_group: int | None = None
        self.pid_namespace: str | None = None
        self._proxy = BrowserEgressProxy(
            policy,
            resolver=resolver,
            connect_timeout=settings.connect_timeout_s,
            idle_timeout=settings.idle_timeout_s,
            max_tunnels=settings.max_tunnels,
            max_bytes=settings.max_bytes,
            worker_id=self.worker_id,
        )
        low, high = CONTROL_PORT_RANGE
        self._control_port = low + secrets.randbelow(high - low + 1)
        self._ws_path = "/" + secrets.token_urlsafe(32)
        self._created = False
        self._started = False
        self._process: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._stderr = bytearray()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    async def __aenter__(self) -> Browser:
        return await self.start()

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self._stop_shielded()

    def confinement_arguments(self) -> list[str]:
        """The ``grenslan.workers.confine`` options for this worker, everything before ``--``."""
        browsers = _browsers_path()
        read_only = ["/usr"]
        read_only += [path for path in ("/lib", "/lib64") if os.path.isdir(path) and not os.path.islink(path)]
        read_only.append(sys.prefix)
        if not Path(sys.base_prefix).is_relative_to("/usr"):
            read_only.append(sys.base_prefix)
        read_only.append(str(browsers))
        # The driver and this package usually lie in the environment already bound; an editable or
        # user-site installation needs its own bind.
        for needed in (playwright_driver(), LAUNCH_SERVER.parent):
            if not any(needed.is_relative_to(path) for path in read_only):
                read_only.append(str(needed))
        arguments = [
            "--relay-port",
            str(RELAY_PORT),
            "--egress-socket",
            str(self.directory / "egress.sock"),
            "--control-socket",
            str(self.directory / "control.sock"),
            "--control-port",
            str(self._control_port),
            "--rlimit-data",
            str(self._settings.rlimit_data),
            "--private-root",
        ]
        for path in read_only:
            arguments += ["--bind-ro", path]
        arguments += ["--bind-rw", str(self.directory)]
        for name in ETC_ALLOWLIST:
            arguments += ["--etc", name]
        return arguments

    def _chromium_arguments(self) -> list[str]:
        return [
            f"--proxy-server=http://127.0.0.1:{RELAY_PORT}",
            "--proxy-bypass-list=<-loopback>",
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            f"--js-flags=--max-old-space-size={self._settings.js_heap_mb}",
        ]

    def _environment(self, driver: Path, browsers: Path) -> dict[str, str]:
        return {
            "HOME": str(self.directory / "home"),
            "TMPDIR": str(self.directory / "tmp"),
            "PLAYWRIGHT_BROWSERS_PATH": str(browsers),
            "PLAYWRIGHT_DRIVER_PACKAGE": str(driver / "package"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }

    async def start(self) -> Browser:
        """Start the confined browser, check its sandbox and return the connected ``Browser``."""
        if self._started:
            raise RuntimeError("a browser worker can be started only once")
        self._started = True
        deadline = time.monotonic() + self._settings.startup_timeout_s
        try:
            return await self._start(deadline)
        except BrowserWorkerUnavailable:
            await self._stop_shielded()
            raise
        except Exception as error:
            await self._stop_shielded()
            raise BrowserWorkerUnavailable(f"the browser worker failed to start: {error!r}") from error
        except BaseException:
            await self._stop_shielded()
            raise

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BrowserWorkerUnavailable(
                f"the browser worker did not start within {self._settings.startup_timeout_s} seconds"
            )
        return remaining

    async def _start(self, deadline: float) -> Browser:
        driver = playwright_driver()
        browsers = _browsers_path()
        arguments = self.confinement_arguments()
        self.directory.mkdir(mode=0o700)
        self._created = True
        for name in ("home", "downloads", "tmp"):
            (self.directory / name).mkdir(mode=0o700)
        await self._build_trust_store(self.directory / "home" / ".pki" / "nssdb")
        await self._start_proxy(self.directory / "egress.sock")
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "grenslan.workers.confine",
            *arguments,
            "--",
            str(driver / "node"),
            str(LAUNCH_SERVER),
            env=self._environment(driver, browsers),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        self._process = process
        self.process_group = process.pid
        # Requested as pipes above.
        assert process.stdin is not None  # noqa: S101
        assert process.stdout is not None  # noqa: S101
        assert process.stderr is not None  # noqa: S101
        self._tasks.append(asyncio.create_task(self._collect(process.stderr, keep=True)))
        try:
            process.stdin.write(json.dumps(self._launch_options(deadline)).encode())
            await process.stdin.drain()
            process.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the launcher exited before reading; its status is reported below
        await self._await_server(process, process.stdout, deadline)
        self.pid_namespace = _children_pid_namespace(process.pid)
        if self.pid_namespace is None:
            raise BrowserWorkerUnavailable("the browser server reported ready but its PID namespace was not found")
        self.browser_process_group = browser_group(process.pid)
        if self.browser_process_group is None:
            raise BrowserWorkerUnavailable("the browser server reported ready but no browser process was found")
        self._tasks.append(asyncio.create_task(self._collect(process.stdout, keep=False)))
        self._playwright = await async_playwright().start()
        endpoint = f"ws+unix://{self.directory / 'control.sock'}:{self._ws_path}"
        browser = await self._playwright.chromium.connect(endpoint, timeout=self._remaining(deadline) * 1000)
        self._browser = browser
        await self._check_sandbox(browser, deadline)
        return browser

    def _launch_options(self, deadline: float) -> dict[str, object]:
        return {
            "chromiumSandbox": True,
            "headless": True,
            "host": "127.0.0.1",
            "port": self._control_port,
            "wsPath": self._ws_path,
            "args": self._chromium_arguments(),
            "downloadsPath": str(self.directory / "downloads"),
            "handleSIGTERM": False,
            "handleSIGINT": False,
            "handleSIGHUP": False,
            "timeout": int(self._remaining(deadline) * 1000),
        }

    async def _build_trust_store(self, database: Path) -> None:
        database.mkdir(mode=0o700, parents=True)
        commands = [["certutil", "-N", "--empty-password", "-d", f"sql:{database}"]]
        for number, anchor in enumerate(self._settings.trust_anchors):
            commands.append(
                ["certutil", "-A", "-t", "C,,", "-n", f"anchor-{number}", "-i", str(anchor), "-d", f"sql:{database}"]
            )
        for command in commands:
            try:
                run = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError:
                raise BrowserWorkerUnavailable("certutil (libnss3-tools) is not installed") from None
            _, error = await run.communicate()
            if run.returncode != 0:
                raise BrowserWorkerUnavailable(f"the browser trust store could not be built: {_tail(error)}")

    async def _start_proxy(self, path: Path) -> None:
        ready = asyncio.Event()

        async def serve() -> None:
            async with anyio.create_task_group() as tasks:
                await tasks.start(self._proxy.serve, path)
                ready.set()

        serving = asyncio.create_task(serve())
        self._tasks.append(serving)
        waiting = asyncio.create_task(ready.wait())
        await asyncio.wait({serving, waiting}, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        if serving.done():
            raise BrowserWorkerUnavailable(f"the egress proxy could not start: {serving.exception()!r}")

    async def _collect(self, stream: asyncio.StreamReader, *, keep: bool) -> None:
        """Read ``stream`` to its end so the pipe never fills; keep only a bounded tail when ``keep``."""
        while chunk := await stream.read(65536):
            if keep:
                self._stderr.extend(chunk)
                del self._stderr[:-DIAGNOSTIC_BYTES]

    async def _await_server(
        self, process: asyncio.subprocess.Process, stdout: asyncio.StreamReader, deadline: float
    ) -> None:
        try:
            line = await asyncio.wait_for(stdout.readline(), self._remaining(deadline))
        except TimeoutError:
            raise BrowserWorkerUnavailable(
                f"the browser server did not start within {self._settings.startup_timeout_s} seconds"
            ) from None
        if not line:
            try:
                status = await asyncio.wait_for(process.wait(), CLOSE_SECONDS)
            except TimeoutError:
                status = None
            await asyncio.sleep(0.1)  # let the stderr reader collect the last output
            if status == NAMESPACE_UNAVAILABLE:
                raise BrowserWorkerUnavailable(f"confinement unavailable: {_tail(self._stderr)}")
            raise BrowserWorkerUnavailable(f"the browser server exited with status {status}: {_tail(self._stderr)}")
        try:
            reply = json.loads(line)
        except ValueError:
            raise BrowserWorkerUnavailable(f"the browser server answered {line[:200]!r}") from None
        if not isinstance(reply, dict) or "port" not in reply:
            error = reply.get("error") if isinstance(reply, dict) else reply
            raise BrowserWorkerUnavailable(f"the browser could not be launched: {error}")
        if reply["port"] != self._control_port:
            raise BrowserWorkerUnavailable(
                f"the browser server listens on port {reply['port']}, not {self._control_port}"
            )

    async def _check_sandbox(self, browser: Browser, deadline: float) -> None:
        """Open a blank page so a renderer exists, then require /proc to show it sandboxed (fail closed)."""
        group = self.browser_process_group
        assert group is not None  # noqa: S101 - set once the server reported ready
        try:
            page = await asyncio.wait_for(browser.new_page(), self._remaining(deadline))
        except TimeoutError:
            raise BrowserWorkerUnavailable(
                f"the self-test page did not open within {self._settings.startup_timeout_s} seconds"
            ) from None
        try:
            while True:
                problems = sandbox_problems(read_processes(group))
                if not problems:
                    return
                if time.monotonic() >= deadline:
                    raise BrowserWorkerUnavailable(
                        "the browser sandbox could not be confirmed within "
                        f"{self._settings.startup_timeout_s} seconds: {'; '.join(problems)}"
                    )
                await asyncio.sleep(SANDBOX_POLL_SECONDS)
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(page.close(), CLOSE_SECONDS)

    async def stop(self) -> None:
        """Close the connection, end every process of the worker, stop the proxy and remove the directory.

        Safe to call more than once, and after the browser has died. The proxy
        and the directory are cleaned up even if an earlier step fails.
        """
        try:
            browser, self._browser = self._browser, None
            if browser is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(browser.close(), CLOSE_SECONDS)
            playwright, self._playwright = self._playwright, None
            if playwright is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(playwright.stop(), CLOSE_SECONDS)
            process, self._process = self._process, None
            if process is not None:
                await self._end_processes(process)
        finally:
            self.process_group = None
            self.browser_process_group = None
            self.pid_namespace = None
            tasks, self._tasks = self._tasks, []
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if self._created:
                self._created = False
                shutil.rmtree(self.directory, ignore_errors=True)
                if self.directory.exists():
                    logger.warning("browser worker %s left its directory %s", self.worker_id, self.directory)

    async def _stop_shielded(self) -> None:
        """Run ``stop()`` to completion, within ``STOP_SECONDS``, even if this task is cancelled meanwhile.

        A cancellation that arrives during the stop is re-raised once the stop has finished.
        """
        stopping = asyncio.ensure_future(asyncio.wait_for(self.stop(), STOP_SECONDS))
        cancelled = False
        while not stopping.done():
            try:
                await asyncio.shield(stopping)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:  # noqa: BLE001 - stop() logs its own problems; a timeout here is reported below
                break
        if not stopping.cancelled() and isinstance(stopping.exception(), TimeoutError):
            logger.warning("browser worker %s did not stop within %s seconds", self.worker_id, STOP_SECONDS)
        if cancelled:
            raise asyncio.CancelledError

    async def _end_processes(self, process: asyncio.subprocess.Process) -> None:
        """SIGTERM the launcher's and the browser's process groups, then SIGKILL whatever outlives the grace period.

        Killing the launcher's group kills the PID namespace's init, which ends
        every process in the namespace. Playwright starts Chromium in a process
        group of its own, and that group is signalled as well. The browser's
        group and the namespace are taken from start, or looked up now if start
        ended before they were recorded. A group is signalled only while it
        still holds one of the worker's processes (``_worker_group_alive``).
        """
        namespace = self.pid_namespace or _children_pid_namespace(process.pid)
        groups = {process.pid}
        browser = self.browser_process_group or browser_group(process.pid)
        if browser is not None:
            groups.add(browser)
        for group in groups:
            _signal_group(group, signal.SIGTERM)
        grace = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < grace and (process.returncode is None or any(map(_worker_group_alive, groups))):
            await asyncio.sleep(0.1)
        for group in groups:
            _signal_group(group, signal.SIGKILL)
        if process.returncode is None:
            # The launcher is this process's unreaped child, so its PID cannot have been reused.
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await process.wait()
        give_up = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < give_up and (
            any(map(_worker_group_alive, groups)) or (namespace is not None and _namespace_alive(namespace))
        ):
            await asyncio.sleep(0.1)
        for group in groups:
            if _worker_group_alive(group):
                logger.warning("browser worker %s: processes of group %d survived SIGKILL", self.worker_id, group)
        if namespace is not None and _namespace_alive(namespace):
            logger.warning("browser worker %s: processes of its PID namespace survived SIGKILL", self.worker_id)
