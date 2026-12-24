"""Parser hosts that misbehave on purpose, run inside the real confinement by the controller's tests.

Run as ``python -m extraction_hosts``: the request's ``probe`` field selects
the behavior. ``network`` and ``files`` report what the worker can reach, in
the reply's metadata, so the test can assert on it; the others crash, hang,
spin, exhaust memory, fill their temporary directories, write to
standard error or send replies the service must refuse.
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time

from grenslan.extraction import host
from grenslan.extraction.host import MAX_HEADER_BYTES, handle, make_undumpable
from grenslan.extraction.protocol import PROTOCOL_VERSION, decode_request, encode_reply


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
        "tables": [],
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


def _read_child_memory(undumpable: bool) -> str:
    """Fork a child that sleeps, then try to read its memory: ``readable`` or the error's name."""
    if undumpable:
        make_undumpable()
    child = os.fork()
    if child == 0:
        time.sleep(30)
        os._exit(0)
    try:
        with open(f"/proc/{child}/mem", "rb") as memory:
            with open(f"/proc/{child}/maps") as maps:
                start = int(maps.readline().split("-")[0], 16)
            memory.seek(start)
            memory.read(16)
        return "readable"
    except OSError as error:
        return type(error).__name__
    finally:
        os.kill(child, 9)
        os.waitpid(child, 0)


def _tesseract() -> tuple[str, str]:
    listed = subprocess.run(
        ["/usr/bin/tesseract", "--list-langs"], capture_output=True, text=True, check=False, timeout=20
    )
    languages = " ".join(line for line in listed.stdout.split()[1:] if not line.startswith("List"))
    return languages, _connect(socket.AF_INET, ("1.1.1.1", 443)).replace("ConnectionRefusedError", "OSError")


def main() -> int:
    header, body = decode_request(sys.stdin.buffer, MAX_HEADER_BYTES, 1 << 30)
    probe = header.get("probe")
    if probe == "sibling":
        _write(encode_reply(_ok(title=_read_child_memory(bool(header.get("undumpable")))), []))
    elif probe == "dumpable":
        host.make_undumpable()
        flag = ctypes.CDLL(None, use_errno=True).prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE
        _write(encode_reply(_ok(title=str(flag)), []))
    elif probe == "exec_dumpable":
        host.make_undumpable()
        program = "import ctypes; print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))"
        child = subprocess.run(  # noqa: S603 - this interpreter, inside the worker
            [sys.executable, "-c", program], capture_output=True, text=True, check=False, timeout=20
        )
        _write(encode_reply(_ok(title=child.stdout.strip()), []))
    elif probe == "tesseract":
        languages, network = _tesseract()
        _write(encode_reply(_ok(title=languages, description=network), []))
    elif probe == "tmp_size":
        stats = os.statvfs("/tmp")  # noqa: S108 - inside the worker's private root
        _write(encode_reply(_ok(title=str(stats.f_blocks * stats.f_frsize)), []))
    elif probe == "network":
        tcp = [_connect(socket.AF_INET, address) for address in (("127.0.0.1", 3128), ("1.1.1.1", 443))]
        unix = [_connect(socket.AF_UNIX, str(path)) for path in header.get("sockets", [])]  # type: ignore[attr-defined]
        _write(encode_reply(_ok(title=" ".join(tcp), description=" ".join(unix)), []))
    elif probe == "files":
        found = [str(path) for path in header.get("paths", []) if os.path.exists(str(path))]  # type: ignore[attr-defined]
        _write(encode_reply(_ok(title=json.dumps(found)), []))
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
        _write(encode_reply(_ok(), [])[:20])
        time.sleep(600)
    elif probe == "noisy":
        sys.stderr.write("diagnostic line from the parser\n" * 40000)
        sys.stderr.flush()
        _write(encode_reply(*handle(header, body)))
    elif probe == "fill_tmp":
        places = ("/tmp", "/dev/shm")  # noqa: S108 - inside the worker's private root
        _write(encode_reply(_ok(title=" ".join(_fill(path) for path in places)), []))
    elif probe == "garbage":
        _write(encode_reply({"protocol": PROTOCOL_VERSION, "status": "ok", "extra": 1}, []))
    else:
        _write(encode_reply(*handle(header, body)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
