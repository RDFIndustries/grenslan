"""A stand-in ``layout`` template for the pool's tests: the real serve loop with a converter that loads nothing.

Each reply reports, from the process that converted, its process ID, whether it is dumpable, its data and CPU
limits, and the token its template drew as it loaded, so tests can tell children and templates apart. A request's
``action`` makes the conversion fail on purpose.
"""

from __future__ import annotations

import ctypes
import json
import os
import resource
import signal
import sys
import time

from grenslan.extraction import layout_server

_PR_GET_DUMPABLE = 3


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
        facts = {
            "pid": os.getpid(),
            "token": self.token,
            "dumpable": ctypes.CDLL(None).prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0),
            "data_limit": resource.getrlimit(resource.RLIMIT_DATA)[0],
            "cpu_limit": resource.getrlimit(resource.RLIMIT_CPU)[0],
        }
        builder = layout_server.document_builder(header)
        builder.metadata(title=json.dumps(facts))
        builder.add("paragraph", body.decode() or "empty")
        return builder.reply(), []


def load(config: dict[str, object]) -> Standin:
    return Standin()


if __name__ == "__main__":
    sys.exit(layout_server.main(load))
