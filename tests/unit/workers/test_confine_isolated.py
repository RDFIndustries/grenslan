"""The launcher without an egress relay, and its CPU-time limit (EXTRACTION-VALIDATION §2, gate E-G08).

A parser worker needs no route off the host at all, so the launcher can run a
command with only loopback and no relay listening. ``--rlimit-cpu`` bounds the
command's CPU time, so a parser that spins is stopped by the kernel. These tests
start real namespaces; a host that refuses them to an unprivileged user reports
them as blocked rather than passing them.
"""

from __future__ import annotations

import signal
import subprocess
import sys
import time
from collections.abc import Sequence

import pytest

from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

pytestmark = pytest.mark.gate("E-G08")


def runtime_binds() -> list[str]:
    paths = ["--bind-ro", "/usr", "--bind-ro", sys.prefix]
    if not sys.base_prefix.startswith("/usr"):
        paths += ["--bind-ro", sys.base_prefix]
    return paths


def launch(*options: str, command: Sequence[str] = (), timeout: float = 30) -> subprocess.CompletedProcess[str]:
    arguments = [sys.executable, "-m", "grenslan.workers.confine", *options]
    arguments += ["--", *command] if command else ["--probe"]
    return subprocess.run(arguments, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    if launch("--private-root").returncode == NAMESPACE_UNAVAILABLE:
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


NETWORK_PROBE = """
import socket
results = []
for host, port in (("127.0.0.1", 3128), ("1.1.1.1", 443)):
    try:
        socket.create_connection((host, port), 1).close()
        results.append("connected")
    except OSError as error:
        results.append(type(error).__name__)
print(" ".join(results))
print(open("/proc/net/dev").read().count(":"))
"""


def test_without_relay_only_loopback_and_no_listener() -> None:
    result = launch("--private-root", *runtime_binds(), command=[sys.executable, "-c", NETWORK_PROBE])
    assert result.returncode == 0, result.stderr
    connections, interfaces = result.stdout.splitlines()
    assert connections.split() == ["ConnectionRefusedError", "OSError"]
    assert interfaces == "1"


def test_without_relay_and_without_private_root_only_loopback() -> None:
    result = launch(command=[sys.executable, "-c", NETWORK_PROBE])
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0].split() == ["ConnectionRefusedError", "OSError"]


@pytest.mark.parametrize("given", [["--relay-port", "3128"], ["--egress-socket", "/nonexistent"]])
def test_relay_options_go_together(given: list[str]) -> None:
    result = launch(*given, "--private-root", command=["/bin/true"])
    assert result.returncode == 2
    assert "--relay-port and --egress-socket go together" in result.stderr


@pytest.mark.parametrize("private", [True, False])
def test_cpu_limit_kills_a_spinning_command(private: bool) -> None:
    options = ["--rlimit-cpu", "1", *(["--private-root", *runtime_binds()] if private else [])]
    started = time.monotonic()
    result = launch(*options, command=[sys.executable, "-c", "while True: pass"], timeout=20)
    assert time.monotonic() - started < 15
    assert result.returncode in (128 + signal.SIGXCPU, 128 + signal.SIGKILL)


def test_cpu_limit_must_be_positive() -> None:
    result = launch("--rlimit-cpu", "0", command=["/bin/true"])
    assert result.returncode == 2
