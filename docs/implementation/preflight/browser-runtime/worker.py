"""Shared helpers for the browser-runtime spikes: one confined browser worker.

Not Grenslan service code or conformance evidence. A worker is a private
directory under /tmp plus ``confine_browser.py`` running Playwright's
browser server (``launch_server.js``) in new user and network namespaces.
The spike process, outside the namespaces, reaches the server through the
launcher's control socket via a loopback TCP relay of its own, and connects
with Playwright's ``browser_type.connect()``. The browser's only route out
is the egress socket given at start.

Process checks read /proc from outside the namespaces, so they do not
depend on anything the browser reports about itself.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CONTROL_PORT = 47000
RELAY_PORT = 3128
DRIVER = Path(sys.prefix) / "lib/python3.12/site-packages/playwright/driver"
BROWSER_EXECUTABLE = "chrome-headless-shell"


def worker_directory() -> Path:
    return Path(tempfile.mkdtemp(prefix="grenslan-worker-", dir="/tmp"))


SCRATCH = (Path("/tmp"), Path("/dev/shm"))


def scratch_entries() -> frozenset[str]:
    """Every entry directly under /tmp and /dev/shm, the places a browser leaves temporary files."""
    found = set()
    for place in SCRATCH:
        try:
            found.update(str(path) for path in place.iterdir())
        except OSError:
            pass
    return frozenset(found)


@dataclass
class Confined:
    directory: Path
    process: subprocess.Popen[bytes]
    control_socket: Path
    baseline: frozenset[str] = frozenset()


def start_confined(directory: Path, command: list[str], *, egress_socket: Path | None = None,
                   wait_for_port: bool = False, rlimit_data: int | None = None,
                   env: dict[str, str] | None = None, wrapper: list[str] | None = None,
                   stdin_data: bytes | None = None) -> Confined:
    control = directory / "control.sock"
    baseline = scratch_entries() - {str(directory)}
    argv = [sys.executable, str(HERE / "confine_browser.py"), "--relay-port", str(RELAY_PORT),
            "--egress-socket", str(egress_socket or directory / "no-egress.sock"),
            "--control-socket", str(control), "--control-port", str(CONTROL_PORT)]
    if rlimit_data is not None:
        argv += ["--rlimit-data", str(rlimit_data)]
    process = subprocess.Popen([*(wrapper or []), *argv, "--", *command], stdout=subprocess.PIPE,
                               stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                               env={**os.environ, **(env or {})}, start_new_session=True)
    if stdin_data is not None and process.stdin is not None:
        process.stdin.write(stdin_data)
        process.stdin.close()
    confined = Confined(directory, process, control, baseline)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        if control.exists() and (not wait_for_port or _control_answers(control)):
            return confined
        time.sleep(0.1)
    return confined


def _control_answers(control: Path) -> bool:
    """True once the server inside accepts: the relay closes at once while nothing listens there."""
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.connect(str(control))
            probe.settimeout(0.5)
            try:
                return probe.recv(1) != b""
            except TimeoutError:
                return True
    except OSError:
        return False


def stop_confined(confined: Confined) -> None:
    # The launcher makes no PID namespace, so Chromium's processes can outlive it;
    # the whole session (process group) is signalled.
    group = confined.process.pid
    if confined.process.poll() is None:
        confined.process.send_signal(signal.SIGTERM)
        try:
            confined.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(group, number)
        except ProcessLookupError:
            break
        time.sleep(1)
    if confined.process.poll() is None:
        confined.process.wait(timeout=10)
    if confined.process.stdout is not None:
        confined.process.stdout.close()
    shutil.rmtree(confined.directory, ignore_errors=True)


class _OutsideRelay:
    """Loopback TCP listener in the container that relays to the worker's control socket."""

    def __init__(self, control: Path) -> None:
        self.control = control
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        upstream = socket.socket(socket.AF_UNIX)
        try:
            upstream.connect(str(self.control))
        except OSError:
            client.close()
            return
        for source, sink in ((client, upstream), (upstream, client)):
            threading.Thread(target=_copy, args=(source, sink), daemon=True).start()

    def close(self) -> None:
        self.listener.close()


def _copy(source: socket.socket, sink: socket.socket) -> None:
    try:
        while chunk := source.recv(65536):
            sink.sendall(chunk)
    except OSError:
        pass
    finally:
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


@dataclass
class Worker(Confined):
    ws_endpoint: str = ""
    ws_path: str = ""
    launch_error: str | None = None
    home: Path = field(default_factory=Path)
    downloads: Path = field(default_factory=Path)
    relay: _OutsideRelay | None = None


def build_nss_db(home: Path, anchors: list[Path]) -> None:
    database = home / ".pki" / "nssdb"
    database.mkdir(parents=True, mode=0o700)
    subprocess.run(["certutil", "-N", "--empty-password", "-d", f"sql:{database}"], check=True, capture_output=True)
    for number, anchor in enumerate(anchors):
        subprocess.run(["certutil", "-A", "-t", "C,,", "-n", f"anchor-{number}", "-i", str(anchor),
                        "-d", f"sql:{database}"], check=True, capture_output=True)


def start_worker(egress_socket: Path | None, *, chromium_args: list[str] | None = None,
                 anchors: list[Path] | None = None, rlimit_data: int | None = None,
                 extra_options: dict[str, Any] | None = None, wrapper: list[str] | None = None) -> Worker:
    directory = worker_directory()
    home, downloads = directory / "home", directory / "downloads"
    home.mkdir(mode=0o700)
    downloads.mkdir(mode=0o700)
    build_nss_db(home, anchors or [])
    ws_path = "/" + secrets.token_urlsafe(24)
    options = {"chromiumSandbox": True, "headless": True, "host": "127.0.0.1", "port": CONTROL_PORT,
               "wsPath": ws_path, "args": chromium_args or [], "downloadsPath": str(downloads),
               "timeout": 30000, **(extra_options or {})}
    env = {"HOME": str(home), "PLAYWRIGHT_DRIVER_PACKAGE": str(DRIVER / "package")}
    confined = start_confined(directory, [str(DRIVER / "node"), str(HERE / "launch_server.js")],
                              egress_socket=egress_socket, rlimit_data=rlimit_data, env=env,
                              wrapper=wrapper, stdin_data=json.dumps(options).encode())
    worker = Worker(confined.directory, confined.process, confined.control_socket, confined.baseline, home=home,
                    downloads=downloads, ws_path=ws_path)
    assert worker.process.stdout is not None
    line = worker.process.stdout.readline().decode().strip()
    reply = json.loads(line) if line.startswith("{") else {"error": line or f"exit {worker.process.poll()}"}
    if "wsEndpoint" not in reply:
        worker.launch_error = reply.get("error", "no endpoint")
        return worker
    worker.relay = _OutsideRelay(worker.control_socket)
    worker.ws_endpoint = f"ws://127.0.0.1:{worker.relay.port}{ws_path}"
    return worker


def stop_worker(worker: Worker) -> None:
    if worker.relay is not None:
        worker.relay.close()
    stop_confined(worker)


@dataclass
class ProcessInfo:
    pid: int
    ppid: int
    cmdline: list[str]
    seccomp: str | None
    seccomp_filters: int
    nspid: list[int]
    namespaces: dict[str, str | None]

    @property
    def kind(self) -> str:
        for argument in self.cmdline:
            if argument.startswith("--type="):
                return argument.removeprefix("--type=")
        return "browser"


def _namespace(pid: int, kind: str) -> str | None:
    try:
        return os.readlink(f"/proc/{pid}/ns/{kind}")
    except OSError as error:
        return f"unreadable: {error.strerror}"


def parse_process(pid: int, arguments: list[str], status: str, namespaces: dict[str, str | None]) -> ProcessInfo | None:
    """A browser process record, or None for any other process.

    A process counts if it runs the browser executable or carries a Chromium
    ``--type=`` argument, so a child that renames its argv[0] is still checked.
    """
    if not arguments or not (arguments[0].endswith(BROWSER_EXECUTABLE)
                             or any(a.startswith("--type=") for a in arguments)):
        return None
    fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    return ProcessInfo(pid, int(fields.get("PPid", "0")), arguments, fields.get("Seccomp", "").strip() or None,
                       int(fields.get("Seccomp_filters", "0").strip() or 0),
                       [int(n) for n in fields.get("NSpid", "").split()], namespaces)


def browser_processes() -> list[ProcessInfo]:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().split(b"\0")
            status = (entry / "status").read_text()
        except OSError:
            continue
        arguments = [a.decode(errors="replace") for a in cmdline if a]
        if len(arguments) == 1:  # Chromium rewrites its command line into one space-joined string
            arguments = arguments[0].split(" ")
        pid = int(entry.name)
        info = parse_process(pid, arguments, status, {kind: _namespace(pid, kind) for kind in ("user", "pid", "net")})
        if info is not None:
            found.append(info)
    return sorted(found, key=lambda p: p.pid)


def _sandbox_problems(browser: ProcessInfo, renderer: ProcessInfo) -> list[str]:
    problems = []
    if renderer.seccomp != "2" or renderer.seccomp_filters <= browser.seccomp_filters:
        problems.append(f"renderer {renderer.pid} has no seccomp filter beyond the browser's")
    if len(renderer.nspid) <= len(browser.nspid):
        problems.append(f"renderer {renderer.pid} is not in a deeper PID namespace")
    if _readable(renderer, browser) and renderer.namespaces["user"] == browser.namespaces["user"]:
        problems.append(f"renderer {renderer.pid} shares the browser's user namespace")
    return problems


def _readable(*processes: ProcessInfo) -> bool:
    return all(not str(p.namespaces["user"]).startswith("unreadable") for p in processes)


class RendererWatch:
    """Samples the browser's processes for a worker's whole life, so short-lived renderers are judged too.

    Each renderer is judged by its last sample, against the browser process,
    because a renderer applies its sandbox shortly after it starts.
    """

    def __init__(self, interval: float = 0.2) -> None:
        self.interval = interval
        self.browser: ProcessInfo | None = None
        self.renderers: dict[int, ProcessInfo] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def record(self, processes: list[ProcessInfo]) -> None:
        for p in processes:
            if p.kind == "browser":
                self.browser = p
            elif p.kind == "renderer":
                self.renderers[p.pid] = p

    def unsandboxed(self) -> list[dict[str, Any]]:
        if self.browser is None:
            return [{"pid": p.pid, "problems": ["no browser process sampled"]} for p in self.renderers.values()]
        return [{"pid": p.pid, "problems": problems} for p in self.renderers.values()
                if (problems := _sandbox_problems(self.browser, p))]

    def __enter__(self) -> RendererWatch:
        def run() -> None:
            while not self._stop.wait(self.interval):
                self.record(browser_processes())
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()

    def summary(self) -> dict[str, Any]:
        return {"renderers_seen": len(self.renderers), "unsandboxed": self.unsandboxed()}


def assert_sandboxed(processes: list[ProcessInfo]) -> dict[str, Any]:
    """Evidence that every renderer is in Chromium's sandbox; raises AssertionError if not.

    Every process in the container already has Docker's seccomp filter, so
    ``Seccomp: 2`` alone proves nothing. A sandboxed renderer has more
    seccomp filters than the browser process (Chromium's own BPF policy on
    top) and sits in a deeper PID namespace (more ``NSpid`` entries). Where
    a user namespace link cannot be read, that comparison is skipped and the
    process is listed in ``user_namespace_unreadable``.
    """
    browsers = [p for p in processes if p.kind == "browser"]
    renderers = [p for p in processes if p.kind == "renderer"]
    evidence: dict[str, Any] = {
        "processes": [{"pid": p.pid, "kind": p.kind, "seccomp": p.seccomp, "seccomp_filters": p.seccomp_filters,
                       "nspid": p.nspid, "namespaces": p.namespaces} for p in processes],
        "no_sandbox_flag": [p.pid for p in processes if "--no-sandbox" in p.cmdline],
    }
    problems = []
    if len(browsers) != 1:
        problems.append(f"{len(browsers)} browser processes")
    if not renderers:
        problems.append("no renderer process")
    if evidence["no_sandbox_flag"]:
        problems.append("--no-sandbox present")
    for browser in browsers[:1]:
        for renderer in renderers:
            problems += _sandbox_problems(browser, renderer)
        evidence["user_namespace_unreadable"] = [p.pid for p in [*browsers[:1], *renderers] if not _readable(p)]
    evidence["problems"] = problems
    if problems:
        raise AssertionError(json.dumps(evidence))
    return evidence


def secret_in_command_lines(secret: str) -> list[int]:
    """PIDs of any process whose command line contains ``secret``."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if secret.encode() in (entry / "cmdline").read_bytes():
                    found.append(int(entry.name))
            except OSError:
                pass
    return found


def assert_clean(worker: Confined) -> dict[str, Any]:
    """After stop: no process from the worker remains and nothing new is left in /tmp or /dev/shm.

    Checks Chromium's processes, the launcher and Node, and every entry that
    appeared under /tmp or /dev/shm since the worker started (the worker's own
    directory included), so files a browser writes outside its directory count.
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (browser_processes() or _worker_helpers()):
        time.sleep(0.2)
    evidence = {"browser_processes_left": [p.pid for p in browser_processes()],
                "helper_processes_left": _worker_helpers(),
                "launcher_exit": worker.process.poll(),
                "scratch_left": sorted(scratch_entries() - worker.baseline),
                "directory_left": worker.directory.exists()}
    if (evidence["browser_processes_left"] or evidence["helper_processes_left"] or evidence["scratch_left"]
            or evidence["launcher_exit"] is None):
        raise AssertionError(json.dumps(evidence))
    return evidence


def _worker_helpers() -> list[int]:
    """PIDs of any confining launcher or browser server still running."""
    return [pid for name in (b"confine_browser.py", b"launch_server.js") for pid in _pids_with(name)]


def _pids_with(fragment: bytes) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            try:
                if fragment in (entry / "cmdline").read_bytes():
                    found.append(int(entry.name))
            except OSError:
                pass
    return found


SIOCSIFADDR = 0x8916
SIOCSIFNETMASK = 0x891C


def enter_outer_namespace(addresses: list[str]) -> None:
    """Move this process into new user and network namespaces with ``addresses`` on loopback.

    Keeps the real user and group IDs (Chromium refuses a sandboxed launch as
    uid 0). Must run before any thread starts. Addresses are IPv4 aliases of
    ``lo`` set by ioctl, which needs only the capabilities this process has
    in its own new namespace.
    """
    import fcntl
    import struct

    from grenslan.searxng.confine import bring_up_loopback, enter_namespaces

    enter_namespaces()
    bring_up_loopback()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        for number, address in enumerate(addresses):
            name = f"lo:{number}".encode()
            fcntl.ioctl(control, SIOCSIFADDR, struct.pack("16sHH4s8x", name, socket.AF_INET, 0, socket.inet_aton(address)))
            fcntl.ioctl(control, SIOCSIFNETMASK,
                        struct.pack("16sHH4s8x", name, socket.AF_INET, 0, socket.inet_aton("255.255.255.255")))
