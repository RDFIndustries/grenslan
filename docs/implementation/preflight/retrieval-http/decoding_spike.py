"""Disposable preflight spike S2: Content-Encoding handling and expansion bombs.

Not Grenslan service code or conformance evidence. Measures how a streamed
response with ``Content-Encoding`` gzip, deflate (zlib-wrapped and raw) or br
can be decoded incrementally with a cap on decoded bytes and on the
expansion ratio, so that a compression bomb is stopped early with bounded
memory. Also records what happens with an encoding the request did not ask
for and with a body mislabelled as gzip. The origin runs in a separate
process; each case runs in its own forked process so its peak memory is its
own. Loopback only.

Run through run.sh, which supplies brotli in a throwaway environment.
Usage: python decoding_spike.py
"""

from __future__ import annotations

import gzip
import json
import multiprocessing
import resource
import socket
import time
import zlib
from collections.abc import Iterator
from typing import Any

import anyio
import brotli
import httpcore2

from grenslan.network.backend import PolicyBackend
from grenslan.network.policy import NetworkPolicy

MAX_DECODED = 64 * 1024 * 1024
MAX_RATIO = 100
BOMB_DECODED = 10 * 1024**3
TEXT = b"Grenslan decoding preflight. " * 4000


def bomb_gzip() -> Iterator[bytes]:
    """A gzip stream of BOMB_DECODED zero bytes, produced lazily as the client reads it."""
    compressor = zlib.compressobj(9, zlib.DEFLATED, 31)
    block = bytes(1024 * 1024)
    for _ in range(BOMB_DECODED // len(block)):
        if out := compressor.compress(block):
            yield out
    yield compressor.flush()


def bomb_brotli() -> Iterator[bytes]:
    # brotli has no incremental compressor here that keeps memory bounded, so a 1 GiB bomb is built once.
    yield brotli.compress(bytes(1024**3), quality=5)


ROUTES: dict[str, tuple[str, Any]] = {
    "/gzip": ("gzip", lambda: [gzip.compress(TEXT)]),
    "/deflate-zlib": ("deflate", lambda: [zlib.compress(TEXT)]),
    "/deflate-raw": ("deflate", lambda: [_raw_deflate(TEXT)]),
    "/br": ("br", lambda: [brotli.compress(TEXT)]),
    "/unrequested-gzip": ("gzip", lambda: [gzip.compress(TEXT)]),
    "/mislabelled-gzip": ("gzip", lambda: [TEXT]),
    "/bomb-gzip": ("gzip", bomb_gzip),
    "/bomb-br": ("br", bomb_brotli),
}


def _raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
    return compressor.compress(data) + compressor.flush()


def origin(listener: socket.socket) -> None:
    while True:
        connection, _ = listener.accept()
        with connection:
            request = connection.recv(65536).decode("latin-1")
            path = request.split(" ", 2)[1]
            encoding, body = ROUTES[path]
            connection.sendall(
                f"HTTP/1.1 200 OK\r\nContent-Encoding: {encoding}\r\nConnection: close\r\n\r\n".encode()
            )
            try:
                for part in body():
                    connection.sendall(part)
            except OSError:
                pass


class Stop(Exception):
    def __init__(self, reason: str, encoded: int, decoded: int) -> None:
        super().__init__(reason)
        self.reason, self.encoded, self.decoded = reason, encoded, decoded


class Decoder:
    """Incremental decoder with caps on decoded size and on decoded/encoded ratio."""

    STEP = 64 * 1024

    def __init__(self, encoding: str, max_decoded: int, max_ratio: float | None, ratio_after: int) -> None:
        self.encoding, self.max_decoded, self.max_ratio, self.ratio_after = encoding, max_decoded, max_ratio, ratio_after
        self.encoded = self.decoded = 0
        self._zlib: Any = None
        self._brotli: Any = None
        if encoding == "gzip":
            self._zlib = zlib.decompressobj(31)
        elif encoding == "br":
            self._brotli = brotli.Decompressor()
        elif encoding != "deflate":
            raise Stop(f"unsupported encoding {encoding}", 0, 0)

    def _check(self) -> None:
        if self.decoded > self.max_decoded:
            raise Stop("decoded cap", self.encoded, self.decoded)
        # The ratio is judged only after ``ratio_after`` decoded bytes, so small, well-compressed bodies pass.
        if self.max_ratio is not None and self.decoded > self.ratio_after and self.decoded > self.max_ratio * self.encoded:
            raise Stop("ratio cap", self.encoded, self.decoded)

    def _zlib_feed(self, chunk: bytes) -> Iterator[bytes]:
        if self._zlib is None:  # deflate: zlib-wrapped per RFC 9110, but raw deflate is common in practice
            wrapped = len(chunk) >= 2 and (chunk[0] & 0x0F) == 8 and ((chunk[0] << 8) | chunk[1]) % 31 == 0
            self._zlib = zlib.decompressobj(15 if wrapped else -15)
        data = chunk
        while data:
            out = self._zlib.decompress(data, self.STEP)
            data = self._zlib.unconsumed_tail
            yield out

    def _brotli_feed(self, chunk: bytes) -> Iterator[bytes]:
        yield self._brotli.process(chunk, output_buffer_limit=self.STEP)
        while not self._brotli.can_accept_more_data():
            yield self._brotli.process(b"", output_buffer_limit=self.STEP)

    def _drain(self) -> Iterator[bytes]:
        if self._brotli is not None:
            while not self._brotli.is_finished():
                out = self._brotli.process(b"", output_buffer_limit=self.STEP)
                if not out:
                    raise Stop("truncated br data", self.encoded, self.decoded)
                yield out
        elif self._zlib is not None:
            yield self._zlib.flush()
            if not self._zlib.eof:
                raise Stop(f"truncated {self.encoding} data", self.encoded, self.decoded)

    def finish(self) -> Iterator[bytes]:
        """Output still buffered at the end of the stream; a stream that ends early is an error."""
        for out in self._drain():
            self.decoded += len(out)
            self._check()
            yield out

    def feed(self, chunk: bytes) -> Iterator[bytes]:
        self.encoded += len(chunk)
        try:
            parts = self._brotli_feed(chunk) if self._brotli is not None else self._zlib_feed(chunk)
            for out in parts:
                self.decoded += len(out)
                self._check()
                yield out
        except (zlib.error, brotli.error) as error:
            raise Stop(f"invalid {self.encoding} data: {error}", self.encoded, self.decoded) from error


def run_case(port: int, path: str, accept: str, max_ratio: float | None, ratio_after: int, queue: Any) -> None:
    async def main() -> dict[str, Any]:
        policy = NetworkPolicy.from_scope({
            "destinations": [{"scheme": "http", "host": "origin.test", "port": port, "allow_private_address": True}],
            "public_web": False, "allow_outbound_http": True,
        })

        async def resolver(host: str, port: int) -> list[str]:
            return ["127.0.0.1"]

        result: dict[str, Any] = {"accept_encoding": accept, "ratio_cap": max_ratio, "ratio_after_bytes": ratio_after}
        started = time.monotonic()
        async with httpcore2.AsyncConnectionPool(network_backend=PolicyBackend(policy, resolver), retries=0) as pool:
            async with pool.stream("GET", f"http://origin.test:{port}{path}",
                                   headers=[(b"Accept-Encoding", accept.encode())]) as response:
                encoding = next((v.decode() for k, v in response.headers if k.lower() == b"content-encoding"), "")
                requested = {e.strip() for e in accept.split(",")}
                result["content_encoding"] = encoding
                result["unrequested"] = encoding not in requested
                decoder = Decoder(encoding, MAX_DECODED, max_ratio, ratio_after)
                decoded_tail = b""
                try:
                    async for chunk in response.aiter_stream():
                        for out in decoder.feed(chunk):
                            decoded_tail = (decoded_tail + out)[-32:]
                    for out in decoder.finish():
                        decoded_tail = (decoded_tail + out)[-32:]
                    result["outcome"] = "decoded"
                    result["matches_original"] = decoder.decoded == len(TEXT) and decoded_tail == TEXT[-32:]
                except Stop as stop:
                    result["outcome"] = f"stopped: {stop.reason}"
                result["encoded_bytes"] = decoder.encoded
                result["decoded_bytes"] = decoder.decoded
        result["seconds"] = round(time.monotonic() - started, 2)
        result["peak_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return result

    queue.put(anyio.run(main))


def main() -> dict[str, Any]:
    context = multiprocessing.get_context("fork")
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = context.Process(target=origin, args=(listener,), daemon=True)
    server.start()
    listener.close()
    small, mib = 64 * 1024, 1024 * 1024
    cases = [
        ("/gzip", "gzip, deflate", MAX_RATIO, small),
        ("/gzip", "gzip, deflate", MAX_RATIO, mib),
        ("/deflate-zlib", "gzip, deflate", MAX_RATIO, mib),
        ("/deflate-raw", "gzip, deflate", MAX_RATIO, mib),
        ("/br", "gzip, deflate, br", MAX_RATIO, mib),
        ("/unrequested-gzip", "identity", MAX_RATIO, mib),
        ("/mislabelled-gzip", "gzip, deflate", MAX_RATIO, mib),
        ("/bomb-gzip", "gzip, deflate", None, mib),
        ("/bomb-gzip", "gzip, deflate", MAX_RATIO, mib),
        ("/bomb-br", "gzip, deflate, br", None, mib),
        ("/bomb-br", "gzip, deflate, br", MAX_RATIO, mib),
    ]
    results: dict[str, Any] = {"decoded_cap_bytes": MAX_DECODED, "ratio_cap": MAX_RATIO,
                               "brotli_version": brotli.__version__, "cases": []}
    try:
        for path, accept, ratio, ratio_after in cases:
            queue = context.Queue()
            worker = context.Process(target=run_case, args=(port, path, accept, ratio, ratio_after, queue))
            worker.start()
            outcome = queue.get(timeout=300)
            worker.join()
            results["cases"].append({"path": path, **outcome})
    finally:
        server.kill()
        server.join()
    return results


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
