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


@dataclass
class Confined:
    directory: Path
    process: subprocess.Popen[bytes]
    control_socket: Path


def start_confined(directory: Path, command: list[str], *, egress_socket: Path | None = None,
                   wait_for_port: bool = False, rlimit_data: int | None = None,
                   env: dict[str, str] | None = None) -> Confined:
    control = directory / "control.sock"
    argv = [sys.executable, str(HERE / "confine_browser.py"), "--relay-port", str(RELAY_PORT),
            "--egress-socket", str(egress_socket or directory / "no-egress.sock"),
            "--control-socket", str(control), "--control-port", str(CONTROL_PORT)]
    if rlimit_data is not None:
        argv += ["--rlimit-data", str(rlimit_data)]
    process = subprocess.Popen([*argv, "--", *command], stdout=subprocess.PIPE, env={**os.environ, **(env or {})})
    confined = Confined(directory, process, control)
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
    if confined.process.poll() is None:
        confined.process.send_signal(signal.SIGTERM)
        try:
            confined.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            confined.process.kill()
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
                 extra_options: dict[str, Any] | None = None) -> Worker:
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
    confined = start_confined(directory, [str(DRIVER / "node"), str(HERE / "launch_server.js"), json.dumps(options)],
                              egress_socket=egress_socket, rlimit_data=rlimit_data, env=env)
    worker = Worker(confined.directory, confined.process, confined.control_socket, home=home, downloads=downloads)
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


def browser_processes() -> list[ProcessInfo]:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().split(b"\0")
            status = (entry / "status").read_text()
        except OSError:
            continue
        arguments = [a.decode(errors="replace") for a in cmdline if a]
        if not arguments or not arguments[0].endswith(BROWSER_EXECUTABLE):
            continue
        fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
        pid = int(entry.name)
        found.append(ProcessInfo(pid, int(fields.get("PPid", "0")), arguments, fields.get("Seccomp", "").strip() or None,
                                 {kind: _namespace(pid, kind) for kind in ("user", "pid", "net")}))
    return sorted(found, key=lambda p: p.pid)


def assert_sandboxed(processes: list[ProcessInfo]) -> dict[str, Any]:
    """Evidence that every renderer is in Chromium's sandbox; raises AssertionError if not."""
    browsers = [p for p in processes if p.kind == "browser"]
    renderers = [p for p in processes if p.kind == "renderer"]
    evidence = {
        "processes": [{"pid": p.pid, "kind": p.kind, "seccomp": p.seccomp, "namespaces": p.namespaces} for p in processes],
        "no_sandbox_flag": [p.pid for p in processes if "--no-sandbox" in p.cmdline],
    }
    problems = []
    if not browsers:
        problems.append("no browser process")
    if not renderers:
        problems.append("no renderer process")
    if evidence["no_sandbox_flag"]:
        problems.append("--no-sandbox present")
    for renderer in renderers:
        if renderer.seccomp != "2":
            problems.append(f"renderer {renderer.pid} Seccomp {renderer.seccomp}")
        for browser in browsers:
            for kind in ("user", "pid"):
                if renderer.namespaces[kind] == browser.namespaces[kind]:
                    problems.append(f"renderer {renderer.pid} shares the browser's {kind} namespace")
    evidence["problems"] = problems
    if problems:
        raise AssertionError(json.dumps(evidence))
    return evidence


def assert_clean(worker: Confined) -> dict[str, Any]:
    """After stop: no browser process remains and the worker directory is gone."""
    deadline = time.monotonic() + 10
    while browser_processes() and time.monotonic() < deadline:
        time.sleep(0.2)
    remaining = [p.pid for p in browser_processes()]
    evidence = {"browser_processes_left": remaining, "directory_left": worker.directory.exists(),
                "launcher_exit": worker.process.poll()}
    if remaining or evidence["directory_left"]:
        raise AssertionError(json.dumps(evidence))
    return evidence
