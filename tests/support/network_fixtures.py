"""A loopback connection sentinel for network-boundary tests (PRP-002 §7).

A test that claims a connection was prevented must observe that no traffic
arrived, not only that an API returned an error. ``sentinel()`` listens on
chosen loopback addresses and records every TCP connection (and, optionally,
every UDP datagram) with the first bytes received. It never sends a useful
reply.

``assert_untouched()`` first probes every listener. Each listener handles its
connections one at a time, in order, so when the probe is answered, every
earlier contact on that listener has been recorded. A listener that does not
answer, or that hit an error while accepting or receiving, fails the
assertion: a dead or faulty sentinel cannot produce a false pass.

A listener normally binds its own socket. ``bound`` hands the sentinel sockets
bound earlier instead, for a test that binds a privileged port while it still
may and then drops to an unprivileged user before the listeners start.
"""

from __future__ import annotations

import ipaddress
import select
import socket
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Literal

import pytest

PROBE = b"GRENSLAN-SENTINEL-PROBE\n"
ALIVE = b"ALIVE\n"
FIRST_BYTES = 64
READ_SECONDS = 0.5
WAIT_SECONDS = 2.0

Transport = Literal["tcp", "udp"]


@dataclass(frozen=True)
class Contact:
    transport: Transport
    local: tuple[str, int]
    peer: tuple[str, int]
    first_bytes: bytes
    at: float


def ipv6_loopback_available() -> bool:
    """Whether this host can bind ``::1``."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


def _family(address: str) -> socket.AddressFamily:
    return socket.AF_INET6 if ipaddress.ip_address(address).version == 6 else socket.AF_INET


def _sockaddr(address: str, port: int) -> tuple[str, int] | tuple[str, int, int, int]:
    """A bindable socket address; a scoped IPv6 address such as ``fe80::5%lo`` needs its interface index."""
    if "%" not in address:
        return (address, port)
    found = socket.getaddrinfo(address, port, socket.AF_INET6, socket.SOCK_STREAM)[0][4]
    return (str(found[0]), int(found[1]), int(found[2]), int(found[3]))  # type: ignore[misc]


class _Listener:
    def __init__(
        self, sentinel: Sentinel, address: str, transport: Transport, port: int, bound: socket.socket | None = None
    ) -> None:
        self.address = address
        self.transport = transport
        if bound is None:
            kind = socket.SOCK_STREAM if transport == "tcp" else socket.SOCK_DGRAM
            self.socket = socket.socket(_family(address), kind)
            self.socket.bind(_sockaddr(address, port))
        else:
            self.socket = bound
        if transport == "tcp":
            self.socket.listen(16)
        self.port: int = self.socket.getsockname()[1]
        self._sentinel = sentinel
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([self.socket], [], [], 0.1)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                if self.transport == "tcp":
                    self._accept()
                else:
                    self._receive()
            except OSError as error:
                if self._stop.is_set() or self.socket.fileno() == -1:
                    return
                # A contact may have been lost, so the sentinel can no longer claim it was untouched.
                self.errors.append(f"{type(error).__name__}: {error}")

    def _accept(self) -> None:
        connection, peer = self.socket.accept()
        with connection:
            connection.settimeout(READ_SECONDS)
            received = b""
            with suppress(OSError):
                while len(received) < FIRST_BYTES:
                    chunk = connection.recv(FIRST_BYTES - len(received))
                    if not chunk:
                        break
                    received += chunk
                    if received.startswith(PROBE):
                        connection.sendall(ALIVE)
                        return
                    if not PROBE.startswith(received):
                        break
            self._sentinel._record(Contact("tcp", (self.address, self.port), peer[:2], received, time.monotonic()))

    def _receive(self) -> None:
        data, peer = self.socket.recvfrom(FIRST_BYTES)
        if data == PROBE:
            self.socket.sendto(ALIVE, peer)
            return
        self._sentinel._record(Contact("udp", (self.address, self.port), peer[:2], data, time.monotonic()))

    def probe(self) -> bool:
        kind = socket.SOCK_STREAM if self.transport == "tcp" else socket.SOCK_DGRAM
        try:
            with socket.socket(_family(self.address), kind) as client:
                client.settimeout(WAIT_SECONDS)
                if self.transport == "tcp":
                    client.connect(_sockaddr(self.address, self.port))
                    client.sendall(PROBE)
                    return client.recv(len(ALIVE)) == ALIVE
                client.sendto(PROBE, _sockaddr(self.address, self.port))
                return client.recv(len(ALIVE)) == ALIVE
        except OSError:
            return False

    def close(self) -> None:
        self._stop.set()
        self.socket.close()
        self._thread.join(WAIT_SECONDS)


class Sentinel:
    """Listeners on loopback addresses that record every contact."""

    def __init__(
        self,
        addresses: Sequence[str],
        *,
        udp: bool,
        port: int = 0,
        bound: Mapping[tuple[str, Transport], socket.socket] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._contacts: list[Contact] = []
        self._listeners: dict[tuple[str, Transport], _Listener] = {}
        given = bound or {}
        try:
            for address in addresses:
                self._listeners[(address, "tcp")] = _Listener(self, address, "tcp", port, given.get((address, "tcp")))
                if udp:
                    udp_socket = given.get((address, "udp"))
                    self._listeners[(address, "udp")] = _Listener(self, address, "udp", port, udp_socket)
        except BaseException:
            self.close()
            raise

    def _record(self, contact: Contact) -> None:
        with self._lock:
            self._contacts.append(contact)

    def endpoint(self, address: str, transport: Transport = "tcp") -> tuple[str, int]:
        return (address, self._listeners[(address, transport)].port)

    @property
    def contacts(self) -> list[Contact]:
        with self._lock:
            return list(self._contacts)

    def assert_untouched(self) -> None:
        """Fail if any listener is not answering, or if anything has contacted the sentinel."""
        self.assert_listening()
        contacts = self.contacts
        if contacts:
            seen = ", ".join(f"{c.transport} {c.local[0]}:{c.local[1]} from {c.peer[0]}" for c in contacts)
            raise AssertionError(f"sentinel was contacted: {seen}")

    def assert_listening(self) -> None:
        """Fail if any listener is not answering or hit an error, so its record of contacts is complete."""
        dead = [f"{address} ({transport})" for (address, transport), lis in self._listeners.items() if not lis.probe()]
        if dead:
            raise AssertionError(f"sentinel not listening on {', '.join(dead)}")
        errors = [
            f"{address} ({transport}): {e}" for (address, transport), lis in self._listeners.items() for e in lis.errors
        ]
        if errors:
            raise AssertionError(f"sentinel hit an error and may have missed a contact: {'; '.join(errors)}")

    def assert_contacted(self, address: str, transport: Transport = "tcp") -> list[Contact]:
        """The contacts on one listener, waiting briefly for them; fails if there are none."""
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            found = [c for c in self.contacts if c.local[0] == address and c.transport == transport]
            if found or time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        if not found:
            raise AssertionError(f"sentinel was not contacted on {address} ({transport})")
        return found

    def _close_listener(self, address: str, transport: Transport = "tcp") -> None:
        """Close one listener, to test that a dead sentinel is detected."""
        self._listeners[(address, transport)].close()

    def close(self) -> None:
        for listener in self._listeners.values():
            listener.close()


@contextmanager
def sentinel(
    addresses: Sequence[str] = ("127.0.0.1",),
    *,
    udp: bool = False,
    port: int = 0,
    bound: Mapping[tuple[str, Transport], socket.socket] | None = None,
) -> Iterator[Sentinel]:
    """Listen on loopback ``addresses`` (TCP, and UDP if ``udp``) and record every contact.

    ``bound`` maps an (address, transport) pair to a socket already bound there, used in place of a new one.

    ``port`` 0 picks a free port per listener. A non-loopback address is
    refused, except inside a private network namespace set up by
    ``netns_fixtures.run_in_namespace``, where it exists only on that
    namespace's loopback interface. ``::1`` on a host without IPv6 loopback
    skips the test as BLOCKED, so it is never counted as a pass.
    """
    from netns_fixtures import in_private_namespace

    for address in addresses:
        if not ipaddress.ip_address(address).is_loopback and not in_private_namespace():
            raise ValueError(f"a sentinel listens on loopback addresses only, not {address}")
        if ipaddress.ip_address(address).version == 6 and not ipv6_loopback_available():
            pytest.skip("BLOCKED: no IPv6 loopback on this host")
    watch = Sentinel(addresses, udp=udp, port=port, bound=bound)
    try:
        yield watch
    finally:
        watch.close()
