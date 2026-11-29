"""Disposable harness check B0: the confined launcher's inbound control relay.

Not Grenslan service code or conformance evidence. Inside the spike
container, runs a plain HTTP server under ``confine_browser.py`` and shows
that it is reachable from outside only through the control socket, and that
a process inside the namespace cannot reach a listener on the container's
own loopback. A control leaves a directory in /tmp from inside a worker and
shows that the cleanup check reports it.

Usage (through run.sh): python relay_check.py
"""

from __future__ import annotations

import json
import socket
import sys
from typing import Any

from worker import CONTROL_PORT, assert_clean, start_confined, stop_confined, worker_directory

INSIDE_CHECK = (
    "import socket,sys\n"
    "try:\n"
    "    socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=3).close(); print('reachable')\n"
    "except OSError as error:\n"
    "    print('unreachable', error.errno)\n"
)


def http_get_over_unix(path: str) -> str:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(path)
        client.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
        status = client.recv(64).split(b"\r\n", 1)[0].decode()
    return f"ok:{status.split()[1]}" if status.startswith("HTTP/") else status


def main() -> dict[str, Any]:
    results: dict[str, Any] = {}
    directory = worker_directory()
    server = start_confined(directory, [sys.executable, "-m", "http.server", str(CONTROL_PORT), "--bind", "127.0.0.1"],
                            wait_for_port=True)
    try:
        results["control_relay"] = http_get_over_unix(str(server.control_socket))
    finally:
        stop_confined(server)
    with socket.create_server(("127.0.0.1", 0)) as outside:
        directory = worker_directory()
        probe = start_confined(directory, [sys.executable, "-c", INSIDE_CHECK, str(outside.getsockname()[1])])
        out, _ = probe.process.communicate(timeout=30)
        results["inside_to_outside_loopback"] = out.decode().strip().splitlines()[-1]
        stop_confined(probe)
    results["clean"] = [assert_clean(server), assert_clean(probe)]
    leaker = start_confined(worker_directory(), [sys.executable, "-c",
                                                 "import tempfile; tempfile.mkdtemp(prefix='leftover-', dir='/tmp')"])
    leaker.process.communicate(timeout=30)
    stop_confined(leaker)
    try:
        assert_clean(leaker)
        results["cleanup_check_control"] = "not detected"
    except AssertionError as error:
        results["cleanup_check_control"] = f"detected: {error}"
    return results


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
