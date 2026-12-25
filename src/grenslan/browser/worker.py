"""One confined headless browser and its controller host, started, checked and stopped (RETRIEVAL-VALIDATION §5).

A worker owns a private directory, an egress proxy, one Chromium browser
server and the controller host that drives it (AD-437):

- The directory (``grenslan-browser-<worker id>``, mode 0700) holds the
  egress and control sockets, a fresh NSS store under ``home/.pki/nssdb``
  to which the configured anchors are added as trusted CAs, the mount
  points ``home/`` and ``tmp/``, and ``downloads/``. Inside the confinement
  ``home/`` and ``tmp/`` are owner-only ``noexec`` tmpfs mounts sized from
  ``WorkerSettings.local_data_bytes``, so the browser's profile, caches and
  page storage stay in memory within that cap; only the NSS store is bound
  into ``home/`` (read-write: Chromium does not use an NSS store it cannot
  open for writing). ``downloads/``, where Chromium writes downloaded
  files, is an owner-only (0700) directory on the service's disk, bound
  read-write with ``noexec``, ``nosuid`` and ``nodev``; the launcher fails
  closed if those flags cannot be set. A network download is bounded by
  the egress allowance, since Chromium cannot write more than the proxy
  passes it; a page-generated one (``blob:``, ``data:`` or streamed by a
  service worker) never passes the proxy and is bounded by the browser's
  blob storage in the in-memory ``tmp/``. ``downloads_directory`` names the
  directory so that the service can watch its size from outside and
  enforce ``max_download_bytes``. It is deleted with the directory. Chromium verifies certificates
  against its built-in Chrome Root Store as well as the anchors in this NSS
  store, so the anchors add trust and do not replace the public roots; the
  network scope, not the trust store, decides which destinations are
  reachable (RETRIEVAL-VALIDATION §7.9).
- A ``BrowserEgressProxy`` with the worker's own scope, tunnel limit and byte
  allowance listens on ``egress.sock``. The allowance starts at
  ``WorkerSettings.max_bytes``; ``renew_egress`` sets what is left of it,
  so each action can be given its own. It is the browser's only way out, and
  it serves only processes in the worker's PID namespace (the init's relay),
  so another process of the service's user cannot use it.
- ``python -m grenslan.workers.confine`` runs the controller host
  (``python -m grenslan.browser.host``) in new user, network, mount and PID
  namespaces with a private, mostly read-only root whose ``/proc`` lists
  only the worker's own processes. The host starts Playwright's Node with
  ``launch_server.js`` on a loopback port of its own, connects Playwright to
  it, opens a self-test page, and listens on the control port. Inside,
  ``127.0.0.1:3128`` relays to the proxy; the launcher's owner-only
  ``control.sock`` relays to the host's control port, and nothing else is
  accepted inbound.
- The host's options travel on standard input, so the server's random
  WebSocket path appears in no command line or environment. The service
  connects to ``control.sock`` and exchanges only the bounded messages of
  ``grenslan.browser.protocol`` with the host; no Playwright object and no
  page value reaches the service unbounded. No TCP listener exists outside
  the namespaces.

Starting fails closed, and every step, from building the trust store to
the host's ``hello``, is bounded by the startup timeout. If the launcher
cannot confine the process (status 70), the server reports a launch error,
a step does not finish in time, or a sandboxed renderer cannot be seen in
``/proc`` within the startup timeout, the worker is stopped and
``BrowserWorkerUnavailable`` is raised; there is no unconfined or unsandboxed
fallback, and none that runs the controller in the service. A host that
answers ``hello`` with another protocol version fails the start. Stopping
closes the connection, signals the launcher's process
group while the launcher is still unreaped, and the browser's (Playwright
starts Chromium in a group of its own) while a running member of it is in
the worker's PID namespace, waits until no process is left in that
namespace, stops the proxy and removes the directory. A group ID that a
process outside the worker may have reused is never signaled. The
launcher's group holds the namespace's init, and when the init dies the
kernel kills every process in the namespace, so a process that left both
groups ends too.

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
import re
import secrets
import signal
import sys
import tempfile
import time
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

import anyio

import grenslan
from grenslan import temp_directories
from grenslan.browser.profiles import DESKTOP_IDENTITY_SWITCH, DESKTOP_USER_AGENT_SWITCH, USER_AGENT_PATTERN
from grenslan.browser.protocol import PROTOCOL_VERSION, ProtocolViolation, WorkerConnection, read_frame
from grenslan.browser.sandbox import browser_group, read_processes, sandbox_problems
from grenslan.network.backend import Resolver
from grenslan.network.browser_proxy import BrowserEgressProxy
from grenslan.network.policy import NetworkPolicy
from grenslan.workers.confine import ETC_ALLOWLIST, NAMESPACE_UNAVAILABLE

logger = logging.getLogger(__name__)

LAUNCH_SERVER = Path(__file__).with_name("launch_server.js")
# The NSS tool that builds the browser's trust store (Debian's libnss3-tools).
CERTUTIL: tuple[str, ...] = ("certutil",)
RELAY_PORT = 3128
CONTROL_PORT_RANGE = (20000, 60000)
STOP_GRACE_SECONDS = 5.0
CLOSE_SECONDS = 5.0
# The longest browser version a host's hello may report.
MAX_VERSION_CHARS = 64
# Upper bound for a whole stop(): two closes, two grace periods and the task cleanup.
STOP_SECONDS = 2 * CLOSE_SECONDS + 2 * STOP_GRACE_SECONDS + 10
SANDBOX_POLL_SECONDS = 0.2
# The directories that hold what the browser and its pages store, each a sized tmpfs inside the confinement.
LOCAL_DATA = ("home", "tmp")
# Where Chromium writes downloads: on disk, bound noexec, nosuid and nodev inside the confinement.
DOWNLOADS = "downloads"
# The browser's NSS store, built outside and bound into the home tmpfs; Chromium needs it writable.
NSS_DATABASE = Path("home") / ".pki" / "nssdb"
DIAGNOSTIC_BYTES = 2000


class BrowserWorkerUnavailable(Exception):
    """The browser worker could not be started confined and sandboxed; the reason is the message."""


# The only switches extra launch arguments may carry: Clearcote's persona switches, in Chromium's
# "--name=value" form. Anything else could turn off the sandbox, replace the proxy or resolver,
# weaken TLS validation or site isolation, run another program or override the worker's own
# switches. Clearcote's TLS persona is excluded: it may change the key exchanges the browser offers.
PERSONA_SWITCH = re.compile(r"--(fingerprint(-[a-z0-9]+)*|timezone|accept-lang)=[^\s=][^\s]*")
EXCLUDED_PERSONA_SWITCHES = frozenset({"--fingerprint-tls-profile"})


@dataclass(frozen=True)
class WorkerSettings:
    """Limits and trust for one worker. ``runtime_parent`` defaults to the system temporary directory.

    ``local_data_bytes`` caps, in total, the worker's ``home`` and ``tmp``
    directories, which inside the confinement are tmpfs mounts
    (``local_data_sizes``), so what the browser and its pages store there is
    held in memory and never reaches the service's disk. ``max_bytes`` is
    the egress proxy's first allowance, in bytes both ways.

    ``executable`` runs another Chromium-family browser in place of the
    browser the browser manifest names (``DEFAULT_EXECUTABLE``); a
    directory outside those already bound is bound read-only into the
    confinement. ``extra_arguments`` follow the worker's own Chromium
    arguments and may carry only the persona switches ``PERSONA_SWITCH`` admits
    and the desktop identity's ``DESKTOP_IDENTITY_SWITCH``, given whole.
    ``cpu_count`` limits the worker, and so the browser, to that many of the
    processors the service may use; the browser reports the processors it
    may run on.
    """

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
    local_data_bytes: int = 256 * 1024**2
    runtime_parent: Path | None = None
    executable: Path | None = None
    extra_arguments: tuple[str, ...] = ()
    cpu_count: int | None = None
    report_identity: bool = False
    native_identity: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.executable is not None and not self.executable.is_absolute():
            raise ValueError(f"executable must be an absolute path, not {self.executable}")
        for argument in self.extra_arguments:
            name = argument.split("=", 1)[0]
            if argument == DESKTOP_IDENTITY_SWITCH:
                continue
            if name == DESKTOP_USER_AGENT_SWITCH.rstrip("="):
                presented = USER_AGENT_PATTERN.match(argument.removeprefix(DESKTOP_USER_AGENT_SWITCH))
                if presented is None or presented.group(1) != "Chrome":
                    raise ValueError("extra_arguments may set only a desktop Chrome user agent")
                continue
            if PERSONA_SWITCH.fullmatch(argument) is None or name in EXCLUDED_PERSONA_SWITCHES:
                raise ValueError(f"extra_arguments may carry only identity switches, not {name}")

    def launch_executable(self) -> Path:
        """The browser executable the worker starts: the configured one, or the manifest's."""
        return DEFAULT_EXECUTABLE if self.executable is None else self.executable

    def browser_executable_name(self) -> str:
        """The file name of the browser process."""
        return self.launch_executable().name

    def local_data_sizes(self) -> dict[str, int]:
        """Each in-memory directory's cap in bytes: half of ``local_data_bytes`` for ``tmp``, the rest for ``home``."""
        if self.local_data_bytes < len(LOCAL_DATA):
            raise ValueError(f"local_data_bytes must be at least {len(LOCAL_DATA)}")
        tmp = self.local_data_bytes // 2
        return {"tmp": tmp, "home": self.local_data_bytes - tmp}


# A browser makes requests of its own, apart from any page: its component updater asks an update service for
# components. That is not wanted here, and the egress proxy would refuse it. The updater has no switch that turns
# it off, so it is given an address at which nothing answers.
QUIET_ARGUMENTS = ("--component-updater=url-source=http://127.0.0.1:9/none",)
# The full browser puts each site's frames in a process of their own, which its headless shell does not. An
# observation reads a page's content frames through the page's own debugging session, which reaches only the frames
# in the page's process, so frames of other sites are kept there. Each session is a browser of its own, confined as
# a whole, and holds one page.
FRAME_ARGUMENTS = ("--disable-site-isolation-trials",)


def _manifest_executable() -> Path:
    """The browser manifest's binary: the Chromium the release image installs."""
    manifest = json.loads(Path(__file__).with_name("browser.manifest.json").read_text(encoding="utf-8"))
    (binary,) = [entry["path"] for entry in manifest["files"] if entry["role"] == "binary"]
    return Path(binary)


DEFAULT_EXECUTABLE = _manifest_executable()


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


def _group_in_namespace(group: int, namespace: str | None) -> bool:
    """Whether ``group`` has a running (not zombie) member in PID namespace ``namespace``, a ``pid:[inode]`` link.

    Only the worker's own processes run in its PID namespace, so such a group
    is the worker's. Once a group's last member is reaped its ID may be
    reused by an unrelated process, even one whose command line looks like a
    worker's; this check keeps it from being signaled. With no namespace
    known, no group qualifies.
    """
    if namespace is None:
        return False
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            state, _, pgrp = (entry / "stat").read_text().rsplit(")", 1)[1].split()[:3]
            if pgrp != str(group) or state == "Z":
                continue
            if os.readlink(entry / "ns" / "pid") == namespace:
                return True
        except OSError, IndexError, ValueError:
            continue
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
        except OSError, IndexError:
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
    """Send ``number`` to ``group``, which the caller has shown to be the worker's; a refusal is logged, not raised."""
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
        while (server_port := low + secrets.randbelow(high - low + 1)) == self._control_port:
            pass
        self._server_port = server_port
        self._ws_path = "/" + secrets.token_urlsafe(32)
        self._created = False
        self._started = False
        self._process: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._stderr = bytearray()
        self._connection: WorkerConnection | None = None
        self._stopping = asyncio.Lock()

    @property
    def downloads_directory(self) -> Path:
        """Where the browser writes downloads, as the service sees it; never part of an answer."""
        return self.directory / DOWNLOADS

    def renew_egress(self, allowance: int) -> None:
        """Make what is left of the egress proxy's byte allowance exactly ``allowance``; negative raises ValueError."""
        self._proxy.renew(allowance)

    @property
    def egress_remaining(self) -> int:
        """What is left of the egress proxy's byte allowance; at 0 the proxy refuses and closes every tunnel."""
        return self._proxy.bytes_remaining

    async def __aenter__(self) -> WorkerConnection:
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
        executable = self._settings.launch_executable()
        if not executable.is_file():
            raise BrowserWorkerUnavailable(f"the browser executable {executable} is not a file")
        if not any(executable.parent.is_relative_to(path) for path in read_only):
            read_only.append(str(executable.parent))
        # The driver and this package usually lie in the environment already bound; an editable or
        # user-site installation needs its own bind.
        for needed in (playwright_driver(), Path(grenslan.__file__).parent):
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
        if self._settings.cpu_count is not None:
            arguments += ["--cpu-count", str(self._settings.cpu_count)]
        for path in read_only:
            arguments += ["--bind-ro", path]
        arguments += ["--bind-rw", str(self.directory)]
        for name, size in self._settings.local_data_sizes().items():
            arguments += ["--tmpfs", f"{self.directory / name}:{size}"]
        arguments += ["--bind-rw-noexec", str(self.downloads_directory)]
        arguments += ["--bind-rw", str(self.directory / NSS_DATABASE)]
        for name in ETC_ALLOWLIST:
            arguments += ["--etc", name]
        return arguments

    def _chromium_arguments(self) -> list[str]:
        return [
            f"--proxy-server=http://127.0.0.1:{RELAY_PORT}",
            "--proxy-bypass-list=<-loopback>",
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            f"--js-flags=--max-old-space-size={self._settings.js_heap_mb}",
            *QUIET_ARGUMENTS,
            *FRAME_ARGUMENTS,
            *self._settings.extra_arguments,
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

    async def start(self) -> WorkerConnection:
        """Start the confined browser and its host, check its sandbox, and return the connection after ``hello``."""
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

    def create_directory(self) -> None:
        """Create the worker's private directory, its mount points, its downloads directory and an empty NSS store."""
        temp_directories.make("grenslan-browser", self.directory.parent, self.worker_id)
        self._created = True
        for name in LOCAL_DATA:
            (self.directory / name).mkdir(mode=0o700)
        self.downloads_directory.mkdir(mode=0o700)
        # Owner-only whatever the umask left; mkdir has just created it, so it is no link.
        self.downloads_directory.chmod(0o700)
        (self.directory / NSS_DATABASE).mkdir(mode=0o700, parents=True)

    async def _start(self, deadline: float) -> WorkerConnection:
        driver = playwright_driver()
        browsers = _browsers_path()
        arguments = self.confinement_arguments()
        await temp_directories.sweep("grenslan-browser", self.directory.parent)
        self.create_directory()
        await self._before_deadline(deadline, self._build_trust_store(self.directory / NSS_DATABASE), "trust store")
        await self._start_proxy(self.directory / "egress.sock")
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "grenslan.workers.confine",
            *arguments,
            "--",
            *self._confined_command(),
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
            process.stdin.write(json.dumps(self._host_options(deadline)).encode())
            await process.stdin.drain()
            process.stdin.close()
        except BrokenPipeError, ConnectionResetError:
            pass  # the launcher exited before reading; its status is reported below
        await self._await_server(process, process.stdout, deadline)
        self.pid_namespace = _children_pid_namespace(process.pid)
        if self.pid_namespace is None:
            raise BrowserWorkerUnavailable("the browser server reported ready but its PID namespace was not found")
        # The namespace's init relays the browser's connections, so the proxy now serves it and nothing else.
        self._proxy.admit_pid_namespace(self.pid_namespace)
        self.browser_process_group = browser_group(
            process.pid, executable_name=self._settings.browser_executable_name()
        )
        if self.browser_process_group is None:
            raise BrowserWorkerUnavailable("the browser server reported ready but no browser process was found")
        self._tasks.append(asyncio.create_task(self._collect(process.stdout, keep=False)))
        connection = await self._connect(deadline)
        await self._check_sandbox(deadline)
        return connection

    def _confined_command(self) -> list[str]:
        """What the launcher runs inside the confinement: the controller host."""
        return [sys.executable, "-I", "-B", "-m", "grenslan.browser.host"]

    async def _connect(self, deadline: float) -> WorkerConnection:
        """Connect to the host through ``control.sock`` and require its ``hello`` in this protocol's version."""
        reader, writer = await self._before_deadline(
            deadline,
            asyncio.open_unix_connection(str(self.directory / "control.sock")),
            "controller connection",
        )
        try:
            hello = await read_frame(reader, deadline)
        except ProtocolViolation as violation:
            writer.close()
            raise BrowserWorkerUnavailable(f"the controller host sent no valid hello ({violation.kind})") from None
        version = hello.get("browser_version")
        if (
            hello.get("kind") != "hello"
            or hello.get("version") != PROTOCOL_VERSION
            or not isinstance(version, str)
            or not 0 < len(version) <= MAX_VERSION_CHARS
        ):
            writer.close()
            raise BrowserWorkerUnavailable("the controller host does not speak this protocol version")
        native = hello.get("native_identity")
        if native is not None and not isinstance(native, dict):
            writer.close()
            raise BrowserWorkerUnavailable("the controller host reported a malformed browser identity")
        self._connection = WorkerConnection(reader, writer, version, native)
        return self._connection

    async def _before_deadline[T](self, deadline: float, step: Coroutine[Any, Any, T], name: str) -> T:
        """Run ``step`` within what is left of the startup timeout; on timeout it is canceled and start fails."""
        try:
            return await asyncio.wait_for(step, self._remaining(deadline))
        except TimeoutError:
            raise BrowserWorkerUnavailable(
                f"the browser worker's {name} was not ready within {self._settings.startup_timeout_s} seconds"
            ) from None

    def _host_options(self, deadline: float) -> dict[str, object]:
        return {
            "launch": self._launch_options(deadline),
            "control_port": self._control_port,
            "downloads": str(self.downloads_directory),
            "report_identity": self._settings.report_identity,
            "native_identity": self._settings.native_identity,
        }

    def _launch_options(self, deadline: float) -> dict[str, object]:
        options: dict[str, object] = {
            "chromiumSandbox": True,
            "headless": True,
            "host": "127.0.0.1",
            "port": self._server_port,
            "wsPath": self._ws_path,
            "args": self._chromium_arguments(),
            "downloadsPath": str(self.downloads_directory),
            "handleSIGTERM": False,
            "handleSIGINT": False,
            "handleSIGHUP": False,
            "timeout": int(self._remaining(deadline) * 1000),
        }
        options["executablePath"] = str(self._settings.launch_executable())
        return options

    async def _build_trust_store(self, database: Path) -> None:
        commands = [[*CERTUTIL, "-N", "--empty-password", "-d", f"sql:{database}"]]
        for number, anchor in enumerate(self._settings.trust_anchors):
            commands.append(
                [*CERTUTIL, "-A", "-t", "C,,", "-n", f"anchor-{number}", "-i", str(anchor), "-d", f"sql:{database}"]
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
            try:
                _, error = await run.communicate()
            except BaseException:
                # Canceled at the startup deadline, or with the start: certutil must not outlive it.
                with contextlib.suppress(ProcessLookupError):
                    run.kill()
                raise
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

    async def _check_sandbox(self, deadline: float) -> None:
        """Require /proc to show the renderer of the host's self-test page sandboxed (fail closed).

        The host opens the page before it reports ready and closes it once the
        service has configured it, so a renderer exists throughout this check.
        """
        group = self.browser_process_group
        assert group is not None  # noqa: S101 - set once the server reported ready
        while True:
            problems = sandbox_problems(read_processes(group, executable_name=self._settings.browser_executable_name()))
            if not problems:
                return
            if time.monotonic() >= deadline:
                raise BrowserWorkerUnavailable(
                    "the browser sandbox could not be confirmed within "
                    f"{self._settings.startup_timeout_s} seconds: {'; '.join(problems)}"
                )
            await asyncio.sleep(SANDBOX_POLL_SECONDS)

    async def stop(self) -> None:
        """Close the connection, end every process of the worker, stop the proxy and remove the directory.

        Safe to call more than once, concurrently as well, and after the browser
        or the host has died: a second call waits for the first. The proxy and
        the directory are cleaned up even if an earlier step fails.
        """
        async with self._stopping:
            await self._stop()

    async def _stop(self) -> None:
        try:
            connection, self._connection = self._connection, None
            if connection is not None:
                connection.writer.close()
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
                temp_directories.remove(self.directory)
                if self.directory.exists():
                    logger.warning("browser worker %s left its directory %s", self.worker_id, self.directory)

    async def _stop_shielded(self) -> None:
        """Run ``stop()`` to completion, within ``STOP_SECONDS``, even if this task is canceled meanwhile.

        A cancellation that arrives during the stop is re-raised once the stop has finished.
        """
        stopping = asyncio.ensure_future(asyncio.wait_for(self.stop(), STOP_SECONDS))
        canceled = False
        while not stopping.done():
            try:
                await asyncio.shield(stopping)
            except asyncio.CancelledError:
                canceled = True
            except Exception:  # noqa: BLE001 - stop() logs its own problems; a timeout here is reported below
                break
        if not stopping.cancelled() and isinstance(stopping.exception(), TimeoutError):
            logger.warning("browser worker %s did not stop within %s seconds", self.worker_id, STOP_SECONDS)
        if canceled:
            raise asyncio.CancelledError

    async def _end_processes(self, process: asyncio.subprocess.Process) -> None:
        """SIGTERM the launcher's and the browser's process groups, then SIGKILL whatever outlives the grace period.

        Killing the launcher's group kills the PID namespace's init, which ends
        every process in the namespace. The launcher's group is signaled only
        while the launcher has not been reaped, so its ID cannot have been
        reused; once it has exited, the init and the namespace died with it
        (the init's parent-death signal). Playwright starts Chromium in a
        process group of its own, which is signaled as well, but only while
        one of its running members is in the worker's PID namespace
        (``_group_in_namespace``). The browser's group and the namespace are
        taken from start, or, if start ended before they were recorded, looked
        up now by the launcher's PID, but only while the launcher is unreaped:
        a reaped launcher's PID may already belong to another worker's.
        """
        unreaped = process.returncode is None
        namespace = self.pid_namespace or (_children_pid_namespace(process.pid) if unreaped else None)
        browser = self.browser_process_group or (
            browser_group(process.pid, executable_name=self._settings.browser_executable_name()) if unreaped else None
        )

        def owned() -> list[int]:
            groups = [process.pid] if process.returncode is None else []
            if browser is not None and _group_in_namespace(browser, namespace):
                groups.append(browser)
            return groups

        for group in owned():
            _signal_group(group, signal.SIGTERM)
        grace = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < grace and owned():
            await asyncio.sleep(0.1)
        for group in owned():
            _signal_group(group, signal.SIGKILL)
        if process.returncode is None:
            # The launcher is this process's unreaped child, so its PID cannot have been reused.
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await process.wait()
        give_up = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < give_up and namespace is not None and _namespace_alive(namespace):
            await asyncio.sleep(0.1)
        if namespace is not None and _namespace_alive(namespace):
            logger.warning("browser worker %s: processes of its PID namespace survived SIGKILL", self.worker_id)
