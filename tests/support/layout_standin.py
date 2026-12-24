"""A stand-in ``layout`` template for the pool's tests: the real serve loop with a converter that loads nothing.

Each reply reports, from the process that converted, its process ID, whether it is dumpable, its data and CPU
limits, and the token its template drew as it loaded, so tests can tell children and templates apart. A request's
``action`` makes the conversion fail on purpose, or with ``probe`` reports what the child can reach: TCP and Unix
connections and which of the named ``paths`` exist. A ``load-seconds`` file in the models directory slows loading.
"""

from __future__ import annotations

import ctypes
import json
import os
import resource
import signal
import socket
import sys
import time

from grenslan.extraction import layout_server

_PR_GET_DUMPABLE = 3


def _connect(family: socket.AddressFamily, address: tuple[str, int] | str) -> str:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(address)
        return "connected"
    except OSError as error:
        return type(error).__name__


class Standin:
    def __init__(self) -> None:
        self.token = os.urandom(8).hex()

    def convert(self, header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
        action = header.get("action")
        if action == "blowup":
            bytearray(1 << 36)
        if action == "crash":
            os._exit(3)
        if action == "kill-template":
            os.kill(os.getppid(), signal.SIGKILL)
            time.sleep(5)
        if action == "sleep":
            time.sleep(float(header.get("seconds", 30)))  # type: ignore[arg-type]
        facts: dict[str, object] = {
            "pid": os.getpid(),
            "token": self.token,
            "dumpable": ctypes.CDLL(None).prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0),
            "data_limit": resource.getrlimit(resource.RLIMIT_DATA)[0],
            "cpu_limit": resource.getrlimit(resource.RLIMIT_CPU)[0],
        }
        if action == "probe":
            facts["tcp"] = [_connect(socket.AF_INET, (str(host), int(port))) for host, port in header.get("tcp", [])]  # type: ignore[attr-defined]
            facts["unix"] = [_connect(socket.AF_UNIX, str(path)) for path in header.get("sockets", [])]  # type: ignore[attr-defined]
            facts["visible"] = [str(path) for path in header.get("paths", []) if os.path.exists(str(path))]  # type: ignore[attr-defined]
        builder = layout_server.document_builder(header)
        builder.metadata(title=json.dumps(facts))
        builder.add("paragraph", body.decode() or "empty")
        return builder.reply(), []


def load(config: dict[str, object]) -> Standin:
    """A ``load-seconds`` file in the models directory makes loading take that long, as a cold start does."""
    slow = os.path.join(str(config["models_path"]), "load-seconds")
    if os.path.exists(slow):
        with open(slow) as seconds:
            time.sleep(float(seconds.read()))
    return Standin()


def _verify(path: object) -> list[str]:
    """No model files are checked in a stand-in models directory that holds only ``load-seconds``."""
    if os.path.exists(os.path.join(str(path), "load-seconds")):
        return []
    return _real_verify(path)  # type: ignore[arg-type]


if __name__ == "__main__":
    from grenslan.extraction import layout_models

    _real_verify = layout_models.verify
    layout_models.verify = _verify  # type: ignore[assignment]
    sys.exit(layout_server.main(load))
