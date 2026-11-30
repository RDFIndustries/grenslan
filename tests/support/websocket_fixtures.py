"""A WebSocket echo server and client helpers for browser and egress tests (RFC 6455).

``websocket_echo`` serves WebSocket connections over plain TCP or TLS. It
accepts a real browser's opening handshake (any order of headers, a
``Connection`` header listing several tokens, extensions it does not
negotiate) and answers with ``Sec-WebSocket-Accept``. Client frames must be
masked; the server's frames are not. Text frames carry at most 125 bytes:
the fixture has no use for longer payloads, fragmentation or extensions, and
closes the connection with a protocol error when it meets them.

Every text message received is recorded in ``Echo.messages`` and sent back
unchanged. A ping is answered with a pong and a close frame with a close
frame. ``Echo.connections`` counts accepted TCP connections, so a test can
show that nothing reached the server.

The client helpers build a masked handshake and frames and parse the
server's unmasked frames, for tests that speak WebSocket over a raw stream.

Standard library only.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import socket
import socketserver
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_PAYLOAD = 125
MAX_HEAD_BYTES = 16384
SOCKET_TIMEOUT_SECONDS = 10.0

OP_CONTINUATION, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
CLOSE_NORMAL, CLOSE_PROTOCOL_ERROR, CLOSE_UNSUPPORTED, CLOSE_TOO_BIG = 1000, 1002, 1003, 1009


def accept_key(key: str) -> str:
    """The ``Sec-WebSocket-Accept`` value for a client's ``Sec-WebSocket-Key``."""
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")  # noqa: S324 - RFC 6455 handshake


def new_key() -> str:
    return base64.b64encode(os.urandom(16)).decode("ascii")


def upgrade_request(host: str, path: str = "/", *, key: str) -> bytes:
    """A client's opening handshake for ``ws://host/path``."""
    return (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")


def frame(opcode: int, payload: bytes, *, masked: bool) -> bytes:
    """One final frame; clients mask, servers do not."""
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payloads longer than {MAX_PAYLOAD} bytes are not supported")
    if not masked:
        return bytes([0x80 | opcode, len(payload)]) + payload
    mask = os.urandom(4)
    return bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + _unmask(payload, mask)


def text_frame(message: str, *, masked: bool = True) -> bytes:
    return frame(OP_TEXT, message.encode("utf-8"), masked=masked)


def parse_frame(data: bytes) -> tuple[int, bytes, int] | None:
    """``(opcode, payload, bytes consumed)`` for the first complete short frame in ``data``, or None."""
    if len(data) < 2:
        return None
    opcode, length, masked = data[0] & 0x0F, data[1] & 0x7F, bool(data[1] & 0x80)
    if length > MAX_PAYLOAD:
        raise ValueError("extended payload lengths are not supported")
    start = 2 + (4 if masked else 0)
    if len(data) < start + length:
        return None
    payload = data[start : start + length]
    if masked:
        payload = _unmask(payload, data[2:6])
    return opcode, payload, start + length


def _unmask(payload: bytes, mask: bytes) -> bytes:
    return bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))


@dataclass
class Echo:
    port: int
    messages: list[str] = field(default_factory=list)
    connections: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class _ProtocolError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _read_exact(stream: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = stream.recv(count - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


def _read_head(stream: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > MAX_HEAD_BYTES:
            raise EOFError
        chunk = stream.recv(1)  # byte by byte, so nothing after the head is consumed
        if not chunk:
            raise EOFError
        data += chunk
    return data[: data.index(b"\r\n\r\n")]


def _valid_key(key: str) -> bool:
    try:
        return len(base64.b64decode(key, validate=True)) == 16
    except binascii.Error:
        return False


def _handshake(stream: socket.socket) -> bool:
    lines = _read_head(stream).decode("latin-1").split("\r\n")
    method, _, rest = lines[0].partition(" ")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, separator, value = line.partition(":")
        if separator:
            headers[name.strip().lower()] = value.strip()
    tokens = {token.strip().lower() for token in headers.get("connection", "").split(",")}
    key = headers.get("sec-websocket-key", "")
    valid = (
        method == "GET"
        and rest.endswith(" HTTP/1.1")
        and headers.get("upgrade", "").lower() == "websocket"
        and "upgrade" in tokens
        and headers.get("sec-websocket-version") == "13"
        and _valid_key(key)
    )
    if not valid:
        stream.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return False
    stream.sendall(
        (
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n"
        ).encode("ascii")
    )
    return True


def _read_client_frame(stream: socket.socket) -> tuple[int, bytes]:
    first, second = _read_exact(stream, 2)
    if not first & 0x80 or first & 0x70:
        raise _ProtocolError(CLOSE_UNSUPPORTED)  # fragmented, or an extension's reserved bits
    if not second & 0x80:
        raise _ProtocolError(CLOSE_PROTOCOL_ERROR)  # client frames must be masked
    length = second & 0x7F
    if length > MAX_PAYLOAD:
        raise _ProtocolError(CLOSE_TOO_BIG)
    mask = _read_exact(stream, 4)
    return first & 0x0F, _unmask(_read_exact(stream, length), mask)


def _close(stream: socket.socket, code: int) -> None:
    stream.sendall(frame(OP_CLOSE, code.to_bytes(2, "big"), masked=False))


def _serve_frames(stream: socket.socket, echo: Echo) -> None:
    while True:
        try:
            opcode, payload = _read_client_frame(stream)
        except _ProtocolError as error:
            _close(stream, error.code)
            return
        if opcode == OP_TEXT:
            try:
                message = payload.decode("utf-8")
            except UnicodeDecodeError:
                _close(stream, 1007)
                return
            with echo.lock:
                echo.messages.append(message)
            stream.sendall(frame(OP_TEXT, payload, masked=False))
        elif opcode == OP_PING:
            stream.sendall(frame(OP_PONG, payload, masked=False))
        elif opcode == OP_CLOSE:
            stream.sendall(frame(OP_CLOSE, payload[:2], masked=False))
            return
        elif opcode != OP_PONG:
            _close(stream, CLOSE_UNSUPPORTED)
            return


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    echo: Echo
    tls: ssl.SSLContext | None


class _IPv6Server(_Server):
    address_family = socket.AF_INET6


class _Handler(socketserver.BaseRequestHandler):
    server: _Server

    def handle(self) -> None:
        echo = self.server.echo
        with echo.lock:
            echo.connections += 1
        stream: socket.socket = self.request
        stream.settimeout(SOCKET_TIMEOUT_SECONDS)
        try:
            if self.server.tls is not None:
                stream = self.server.tls.wrap_socket(stream, server_side=True)
            if _handshake(stream):
                _serve_frames(stream, echo)
        except (OSError, EOFError, ValueError):
            pass
        finally:
            stream.close()


@contextmanager
def websocket_echo(address: str, port: int, *, tls: ssl.SSLContext | None) -> Iterator[Echo]:
    """Serve WebSocket echo on ``address:port`` (``port`` 0 picks one), over TLS when ``tls`` is given."""
    server_class = _IPv6Server if ":" in address else _Server
    server = server_class((address, port), _Handler)
    echo = Echo(server.server_address[1])
    server.echo = echo
    server.tls = tls
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield echo
    finally:
        server.shutdown()
        server.server_close()
