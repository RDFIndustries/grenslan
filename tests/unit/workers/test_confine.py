"""The launcher that confines workers to a relay (SEARXNG-EGRESS.md S1).

These tests start real namespaces. Where unprivileged user namespaces are
unavailable they are skipped; the supervisor then reports SearXNG as
unavailable, which test_bundled_searxng covers.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import pytest
from anyio.abc import SocketStream

pytestmark = pytest.mark.gate("F-G17")


def launch(
    egress: Path,
    *command: str,
    probe: bool = False,
    extra: Sequence[str] = (),
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    arguments = [
        sys.executable,
        "-m",
        "grenslan.workers.confine",
        "--relay-port",
        "3128",
        "--egress-socket",
        str(egress),
        *extra,
    ]
    arguments += ["--probe"] if probe else ["--", *command]
    return subprocess.run(arguments, capture_output=True, text=True, timeout=30, check=False, input=stdin)  # noqa: S603


@pytest.fixture(autouse=True)
def namespaces_available(tmp_path: Path) -> None:
    if launch(tmp_path / "none", probe=True).returncode != 0:
        pytest.skip("unprivileged user and network namespaces are not available here")


CHILD = """
import socket, sys
print(sorted(name for _, name in socket.if_nameindex()))
try:
    socket.create_connection(("192.0.2.1", 9), timeout=1)
    print("direct: connected")
except OSError as error:
    print("direct:", error.errno)
"""


def test_the_child_sees_only_loopback_and_cannot_connect_out(tmp_path: Path) -> None:
    result = launch(tmp_path / "none", sys.executable, "-c", CHILD)
    assert result.returncode == 0, result.stderr
    interfaces, direct = result.stdout.splitlines()
    assert interfaces == "['lo']"
    assert direct == "direct: 101"  # ENETUNREACH


def test_the_child_keeps_the_callers_user_and_group(tmp_path: Path) -> None:
    result = launch(tmp_path / "none", sys.executable, "-c", "import os; print(os.getuid(), os.getgid())")
    assert result.stdout.split() == [str(os.getuid()), str(os.getgid())]


def test_the_exit_status_is_the_childs(tmp_path: Path) -> None:
    assert launch(tmp_path / "none", sys.executable, "-c", "raise SystemExit(7)").returncode == 7


async def test_the_relay_reaches_the_egress_socket(tmp_path: Path) -> None:
    egress = tmp_path / "egress.sock"

    async def echo(connection: SocketStream) -> None:
        async with connection:
            await connection.send(b"echo:" + await connection.receive())

    listener = await anyio.create_unix_listener(egress)
    child = "import socket; s = socket.create_connection(('127.0.0.1', 3128)); s.sendall(b'hello'); print(s.recv(100))"
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(listener.serve, echo)
        result = await anyio.to_thread.run_sync(lambda: launch(egress, sys.executable, "-c", child))
        tasks.cancel_scope.cancel()
    assert result.stdout.strip() == "b'echo:hello'", result.stderr


def test_any_interface_besides_loopback_stops_confinement(monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.workers import confine

    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    with pytest.raises(confine.ConfinementError, match="unexpected interfaces"):
        confine.require_loopback_only()
    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo")])
    confine.require_loopback_only()


def test_the_launcher_refuses_to_run_with_another_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    from grenslan.workers import confine

    monkeypatch.setattr(confine, "enter_namespaces", lambda: None)
    monkeypatch.setattr(confine, "bring_up_loopback", lambda: None)
    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    arguments = ["--relay-port", "3128", "--egress-socket", "/nonexistent", "--probe"]
    assert confine.main(arguments) == confine.NAMESPACE_UNAVAILABLE


SERVE_READY = """
import socket, time
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", 9222))
server.listen()
connection, _ = server.accept()
connection.sendall(b"ready")
time.sleep(1)
"""


def read_from_socket(path: Path, *, until_data: bool = False) -> bytes:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(5)
                client.connect(str(path))
                received = client.recv(100)
            if received or not until_data:
                return received
            time.sleep(0.05)
        except FileNotFoundError, ConnectionRefusedError:
            time.sleep(0.05)
    raise AssertionError("the control socket never appeared")


@pytest.mark.gate("R-G15")
def test_control_socket_reaches_only_the_control_port(tmp_path: Path) -> None:
    control = tmp_path / "control.sock"
    extra = ["--control-socket", str(control), "--control-port", "9222"]
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(lambda: launch(tmp_path / "none", sys.executable, "-c", SERVE_READY, extra=extra))
        received = read_from_socket(control, until_data=True)
        mode = control.stat().st_mode & 0o777
        result = running.result()
    assert received == b"ready", result.stderr
    assert mode == 0o600


@pytest.mark.gate("R-G15")
def test_control_socket_is_refused_when_the_port_is_closed(tmp_path: Path) -> None:
    control = tmp_path / "control.sock"
    extra = ["--control-socket", str(control), "--control-port", "9222"]
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(
            lambda: launch(tmp_path / "none", sys.executable, "-c", "import time; time.sleep(2)", extra=extra)
        )
        received = read_from_socket(control)
        running.result()
    assert received == b""


@pytest.mark.gate("R-G15")
def test_rlimit_data_is_applied_to_the_child(tmp_path: Path) -> None:
    child = "import resource; print(resource.getrlimit(resource.RLIMIT_DATA))"
    result = launch(tmp_path / "none", sys.executable, "-c", child, extra=["--rlimit-data", "2147483648"])
    assert result.stdout.strip() == "(2147483648, 2147483648)", result.stderr


@pytest.mark.gate("R-G05")
def test_cpu_count_limits_the_processors_the_child_may_run_on(tmp_path: Path) -> None:
    allowed = len(os.sched_getaffinity(0))
    child = "import os; print(len(os.sched_getaffinity(0)))"
    limited = launch(tmp_path / "none", sys.executable, "-c", child, extra=["--cpu-count", "1"])
    assert limited.stdout.strip() == "1", limited.stderr
    generous = launch(tmp_path / "none", sys.executable, "-c", child, extra=["--cpu-count", str(allowed + 8)])
    assert generous.stdout.strip() == str(allowed), generous.stderr


@pytest.mark.gate("R-G15")
def test_child_shares_the_launchers_process_group(tmp_path: Path) -> None:
    child = "import os; print(os.getpgid(0) == os.getpgid(os.getppid()))"
    result = launch(tmp_path / "none", sys.executable, "-c", child)
    assert result.stdout.strip() == "True", result.stderr


def _is_running(pid: int) -> bool:
    """False once the process is gone or is a zombie, which an orphan stays under a PID 1 that never reaps."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError, ProcessLookupError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@pytest.mark.gate("R-G15")
def test_killing_the_launchers_group_stops_grandchildren(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    child = (
        "import subprocess, sys, time\n"
        f"grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(grandchild.pid))\n"
        "time.sleep(60)"
    )
    arguments = [sys.executable, "-m", "grenslan.workers.confine", "--relay-port", "3128"]
    arguments += ["--egress-socket", str(tmp_path / "none"), "--", sys.executable, "-c", child]
    launcher = subprocess.Popen(arguments, start_new_session=True)  # noqa: S603
    try:
        deadline = time.monotonic() + 10
        while not pid_file.exists() or not pid_file.read_text():
            assert time.monotonic() < deadline, "the grandchild never started"
            time.sleep(0.05)
        grandchild = int(pid_file.read_text())
        os.killpg(launcher.pid, signal.SIGKILL)
        launcher.wait(timeout=10)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not _is_running(grandchild):
                return
            time.sleep(0.1)
        os.kill(grandchild, signal.SIGKILL)
        raise AssertionError("the grandchild outlived its launcher's process group")
    finally:
        if launcher.poll() is None:
            launcher.kill()


@pytest.mark.gate("R-G15")
def test_standard_input_reaches_the_child(tmp_path: Path) -> None:
    child = (
        "import os, sys\n"
        "print(sys.stdin.read())\n"
        "print(b'secret-' b'options' in open(f'/proc/{os.getppid()}/cmdline', 'rb').read())"
    )
    result = launch(tmp_path / "none", sys.executable, "-c", child, stdin="secret-options")
    echoed, in_a_command_line = result.stdout.splitlines()[:2]
    assert echoed == "secret-options", result.stderr
    assert in_a_command_line == "False"


def test_a_launcher_started_from_a_thread_that_exits_keeps_running(tmp_path: Path) -> None:
    """The kernel's parent-death signal follows the thread that started the launcher; its exit, while the
    process that started the launcher lives on, does not stop the command."""
    pids = tmp_path / "pids"
    command = [sys.executable, "-m", "grenslan.workers.confine", "--relay-port", "3128"]
    command += ["--egress-socket", str(tmp_path / "none"), "--", sys.executable, "-c", "import time; time.sleep(60)"]
    parent_script = (
        "import subprocess, threading, time\n"
        "def start():\n"
        f"    launcher = subprocess.Popen({command!r}, start_new_session=True)\n"
        f"    open({str(pids)!r}, 'a').write(f'{{launcher.pid}}\\n')\n"
        "    time.sleep(2)  # exits once the launcher has asked for its parent-death signal\n"
        "thread = threading.Thread(target=start)\n"
        "thread.start()\n"
        "thread.join()\n"
        "time.sleep(60)"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_script])  # noqa: S603
    launcher = 0
    try:
        deadline = time.monotonic() + 10
        while not pids.exists() or not pids.read_text().strip():
            assert time.monotonic() < deadline, "the launcher never started"
            time.sleep(0.05)
        launcher = int(pids.read_text().split()[0])
        time.sleep(3)  # past the thread's exit
        assert _is_running(launcher), "the launcher stopped when the thread that started it exited"
    finally:
        parent.kill()
        parent.wait(timeout=10)
        deadline = time.monotonic() + 5
        while launcher and _is_running(launcher) and time.monotonic() < deadline:
            time.sleep(0.1)
        if launcher and _is_running(launcher):
            os.kill(launcher, signal.SIGKILL)


@pytest.mark.gate("R-G22")
def test_a_launcher_whose_parent_dies_stops_its_whole_group(tmp_path: Path) -> None:
    """When the process that started it dies without stopping it, the launcher kills its process group, even a
    command and descendant that ignore SIGTERM, so nothing is left running (bundled SearXNG's runs, T-445)."""
    pids = tmp_path / "pids"
    child = (
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "grandchild = subprocess.Popen([sys.executable, '-c', "
        "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
        f"open({str(pids)!r}, 'a').write(f'{{grandchild.pid}}\\n')\n"
        "time.sleep(60)"
    )
    command = [sys.executable, "-m", "grenslan.workers.confine", "--relay-port", "3128"]
    command += ["--egress-socket", str(tmp_path / "none"), "--", sys.executable, "-c", child]
    parent_script = (
        "import subprocess, sys, time\n"
        f"launcher = subprocess.Popen({command!r}, start_new_session=True)\n"
        f"open({str(pids)!r}, 'a').write(f'{{launcher.pid}}\\n')\n"
        "time.sleep(60)"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_script])  # noqa: S603
    try:
        deadline = time.monotonic() + 10
        while not pids.exists() or len(pids.read_text().split()) < 2:
            assert time.monotonic() < deadline, "the command never started"
            time.sleep(0.05)
        started = [int(pid) for pid in pids.read_text().split()]
        parent.kill()
        parent.wait(timeout=10)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(_is_running(pid) for pid in started):
            time.sleep(0.1)
        left = [pid for pid in started if _is_running(pid)]
        for pid in left:
            os.kill(pid, signal.SIGKILL)
        assert left == [], "processes outlived the launcher's parent"
    finally:
        if parent.poll() is None:
            parent.kill()
