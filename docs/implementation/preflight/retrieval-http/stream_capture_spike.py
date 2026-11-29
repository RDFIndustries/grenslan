"""Disposable preflight spike S1: streaming a response to a scoped temporary file.

Not Grenslan service code or conformance evidence. Measures whether an
httpcore2 pool, built on Grenslan's PolicyBackend as OutboundClient builds
it, can write a large response to an owner-only temporary file while hashing
it, within a byte cap and under cancellation, and leave nothing behind when it
fails. Runs on loopback only; the origin runs in a separate process so its
memory does not count against the measured one.

Usage: python stream_capture_spike.py
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import resource
import socket
import tempfile
import time
from pathlib import Path

import anyio
import httpcore2

from grenslan.network.backend import PolicyBackend
from grenslan.network.policy import NetworkPolicy

PATTERN = bytes(range(256)) * 256  # 64 KiB
TOTAL = 200 * 1024 * 1024
CANCEL_AT = 50 * 1024 * 1024
CAP = 10 * 1024 * 1024


def expected_sha256() -> str:
    digest = hashlib.sha256()
    for _ in range(TOTAL // len(PATTERN)):
        digest.update(PATTERN)
    return digest.hexdigest()


def origin(listener: socket.socket) -> None:
    """Serve TOTAL bytes of PATTERN to each connection, with Content-Length."""
    while True:
        connection, _ = listener.accept()
        with connection:
            connection.recv(65536)
            connection.sendall(
                f"HTTP/1.1 200 OK\r\nContent-Length: {TOTAL}\r\nConnection: close\r\n\r\n".encode()
            )
            try:
                for _ in range(TOTAL // len(PATTERN)):
                    connection.sendall(PATTERN)
            except OSError:
                pass


class CaptureFailed(Exception):
    pass


async def stream_to_file(pool: httpcore2.AsyncConnectionPool, url: str, directory: Path, max_bytes: int,
                         cancel_at: int | None = None) -> tuple[Path, str, int]:
    """Stream ``url`` into a new owner-only file in ``directory``; the file is removed on any failure."""
    path = directory / "original.bin"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(descriptor, "wb") as sink, anyio.CancelScope() as scope:
            async with pool.stream("GET", url) as response:
                async for chunk in response.aiter_stream():
                    size += len(chunk)
                    if size > max_bytes:
                        raise CaptureFailed("too_large")
                    digest.update(chunk)
                    sink.write(chunk)
                    if cancel_at is not None and size >= cancel_at:
                        scope.cancel()
                        await anyio.lowlevel.checkpoint()
        if scope.cancelled_caught:
            raise CaptureFailed("cancelled")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, digest.hexdigest(), size


def open_descriptors() -> int:
    return len(os.listdir("/proc/self/fd"))


async def main() -> dict[str, object]:
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = multiprocessing.get_context("fork").Process(target=origin, args=(listener,), daemon=True)
    server.start()
    listener.close()
    policy = NetworkPolicy.from_scope({
        "destinations": [{"scheme": "http", "host": "origin.test", "port": port, "allow_private_address": True}],
        "public_web": False, "allow_outbound_http": True,
    })

    async def resolver(host: str, port: int) -> list[str]:
        return ["127.0.0.1"]

    url = f"http://origin.test:{port}/"
    results: dict[str, object] = {"body_bytes": TOTAL}
    want = expected_sha256()
    baseline_rss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    try:
        async with httpcore2.AsyncConnectionPool(network_backend=PolicyBackend(policy, resolver), retries=0) as pool:
            work = Path(tempfile.mkdtemp(prefix="grenslan-s1-"))
            descriptors_before = open_descriptors()
            started = time.monotonic()
            path, sha, size = await stream_to_file(pool, url, work, max_bytes=TOTAL)
            elapsed = time.monotonic() - started
            results["full"] = {
                "sha256_matches": sha == want, "size": size, "mode": oct(path.stat().st_mode & 0o777),
                "seconds": round(elapsed, 2), "mib_per_second": round(size / elapsed / 2**20, 1),
                "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "baseline_rss_kib": baseline_rss_kib,
            }
            path.unlink()
            for name, kwargs in (("cancel_at_50_mib", {"max_bytes": TOTAL, "cancel_at": CANCEL_AT}),
                                 ("cap_10_mib", {"max_bytes": CAP})):
                outcome = "completed"
                try:
                    await stream_to_file(pool, url, work, **kwargs)
                except CaptureFailed as error:
                    outcome = str(error)
                results[name] = {
                    "outcome": outcome, "files_left": sorted(p.name for p in work.iterdir()),
                    "descriptors_before": descriptors_before, "descriptors_after": open_descriptors(),
                }
            work.rmdir()
    finally:
        server.kill()
        server.join()
    return results


if __name__ == "__main__":
    print(json.dumps(anyio.run(main), indent=2))
