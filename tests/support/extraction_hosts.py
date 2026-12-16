"""Parser hosts that misbehave on purpose, run inside the real confinement by the controller's tests.

Run as ``python -m extraction_hosts``: the request's ``probe`` field selects
the behavior. ``network`` and ``files`` report what the worker can reach, in
the reply's metadata, so the test can assert on it; the others crash, hang,
spin, exhaust memory, fill their temporary directories, write to
standard error or send replies the service must refuse.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time

from grenslan.extraction.host import MAX_HEADER_BYTES, handle
from grenslan.extraction.protocol import PROTOCOL_VERSION, decode_request


def _ok(**metadata: str) -> dict[str, object]:
    return {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": "html",
        "metadata": metadata,
        "blocks": [],
        "links": [],
        "nodes": [],
        "columns": [],
        "truncated": False,
        "listing_truncated": False,
    }


def _connect(family: socket.AddressFamily, address: tuple[str, int] | str) -> str:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect(address)
        return "connected"
    except OSError as error:
        return type(error).__name__


def _fill(directory: str) -> str:
    """Try to write 8 MiB into ``directory``; the name of the error that stops it, or ``written``."""
    try:
        with open(os.path.join(directory, "fill"), "wb") as file:
            for _ in range(8):
                file.write(b"x" * (1 << 20))
                file.flush()
        return "written"
    except OSError as error:
        return type(error).__name__


def _write(data: bytes) -> None:
    sys.stdout.buffer.write(data)
    sys.stdout.flush()


def main() -> int:
    header, body = decode_request(sys.stdin.buffer, MAX_HEADER_BYTES, 1 << 30)
    probe = header.get("probe")
    if probe == "network":
        tcp = [_connect(socket.AF_INET, address) for address in (("127.0.0.1", 3128), ("1.1.1.1", 443))]
        unix = [_connect(socket.AF_UNIX, str(path)) for path in header.get("sockets", [])]  # type: ignore[attr-defined]
        _write(json.dumps(_ok(title=" ".join(tcp), description=" ".join(unix))).encode())
    elif probe == "files":
        found = [str(path) for path in header.get("paths", []) if os.path.exists(str(path))]  # type: ignore[attr-defined]
        _write(json.dumps(_ok(title=json.dumps(found))).encode())
    elif probe == "crash":
        os.abort()
    elif probe == "hang":
        time.sleep(600)
    elif probe == "spin":
        while True:
            pass
    elif probe == "oom":
        hoard = []
        while True:
            hoard.append(bytearray(16 << 20))
    elif probe == "flood":
        _write(b" " * int(header["flood_bytes"]))  # type: ignore[call-overload]
    elif probe == "partial_hang":
        _write(json.dumps(_ok())[:20].encode())
        time.sleep(600)
    elif probe == "noisy":
        sys.stderr.write("diagnostic line from the parser\n" * 40000)
        sys.stderr.flush()
        _write(json.dumps(handle(header, body)).encode())
    elif probe == "fill_tmp":
        places = ("/tmp", "/dev/shm")  # noqa: S108 - inside the worker's private root
        _write(json.dumps(_ok(title=" ".join(_fill(path) for path in places))).encode())
    elif probe == "garbage":
        _write(json.dumps({"protocol": PROTOCOL_VERSION, "status": "ok", "extra": 1}).encode())
    else:
        _write(json.dumps(handle(header, body)).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
