"""Stand-ins for the system resolver's own nameservers, inside a private network namespace.

A test that claims the system resolver was never asked must watch where the
system resolver actually sends its queries: the nameservers ``/etc/resolv.conf``
names, read at run time (glibc asks ``127.0.0.1`` when it names none, and uses
at most the first three). A lab puts each of those addresses on its
namespace's loopback (``netns_fixtures.run_in_namespace``) and runs a
plain-DNS stand-in there with ``start_stand_ins``. A stand-in answers only
``SYSTEM_ONLY``, with an address the test chooses, and records every name it
is asked, so a positive control can show that a system lookup reaches it.

A lab's own loopback addresses are arbitrary inside its namespace, so
``plan_lab`` keeps them clear of the nameservers: a server whose preferred
address a nameserver holds (such as a customer resolver at ``127.0.0.53`` on a
host running systemd-resolved) moves to the first free spare address. When
``127.0.0.1`` is itself a nameserver (including glibc's fallback when none is
named), its stand-in also serves as the lab's plain-DNS sentinel there, and
the lab asserts it untouched in both roles. Only a clash with an address that
cannot move, such as an HTTPS origin, skips the test as BLOCKED, naming the
clash, so it is never counted as a pass.

``http.server.HTTPServer`` looks up the PTR name of the address it binds, so
a lab whose fixture servers use it sees those reverse lookups at the
stand-ins; ``reverse_names`` gives the names to leave out of what a page or
client is counted as asking.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from dns_fixtures import Running, Zone, plain_server

RESOLV_CONF = Path("/etc/resolv.conf")
GLIBC_DEFAULT_NAMESERVER = "127.0.0.1"
GLIBC_MAX_NAMESERVERS = 3
SYSTEM_ONLY = "system-only.test"
SENTINEL_ADDRESS = "127.0.0.1"
SPARE_LOOPBACK = tuple(f"127.0.0.{n}" for n in range(100, 132))
# Set as RES_OPTIONS in a lab, so a system lookup nothing answers fails after one second instead of glibc's retries.
RES_OPTIONS = "timeout:1 attempts:1"

DnsPair = tuple[socket.socket, socket.socket]


def system_nameservers(path: Path = RESOLV_CONF) -> list[str]:
    """The nameservers the system resolver asks, in order, as ``path`` names them."""
    found: list[str] = []
    for line in path.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "nameserver":
            try:
                address = str(ipaddress.ip_address(fields[1]))
            except ValueError:
                continue
            if address not in found:
                found.append(address)
    return found[:GLIBC_MAX_NAMESERVERS] or [GLIBC_DEFAULT_NAMESERVER]


def require_distinct(nameservers: Iterable[str], lab: Mapping[str, str]) -> None:
    """Skip as BLOCKED if a system nameserver is one of the lab's addresses (``lab`` maps address to role)."""
    clashes = [f"{address} (the lab's {lab[address]})" for address in nameservers if address in lab]
    if clashes:
        pytest.skip(
            f"BLOCKED: the system resolver's nameserver {', '.join(clashes)} is also a lab address, "
            "so no stand-in can watch it"
        )


@dataclass(frozen=True)
class LabAddresses:
    """Where a lab's servers listen, given the system resolver's nameservers."""

    nameservers: tuple[str, ...]
    loopback: Mapping[str, str]  # role -> address
    sentinel_is_stand_in: bool

    def __getitem__(self, role: str) -> str:
        return self.loopback[role]

    @property
    def sentinel_addresses(self) -> list[str]:
        """Where a separate plain-DNS sentinel listens: nowhere when the stand-in at 127.0.0.1 plays that part."""
        return [] if self.sentinel_is_stand_in else [SENTINEL_ADDRESS]


def plan_lab(loopback: Mapping[str, str], fixed: Mapping[str, str], nameservers: Sequence[str]) -> LabAddresses:
    """Place a lab's servers clear of ``nameservers``.

    ``loopback`` maps each movable server's role to its preferred loopback
    address; one a nameserver holds moves to the first spare address that no
    nameserver, other server or preferred address uses. ``fixed`` maps each
    address that cannot move to its role; a nameserver there skips as BLOCKED.
    """
    require_distinct(nameservers, fixed)
    taken = {*nameservers, SENTINEL_ADDRESS}
    spares = [address for address in SPARE_LOOPBACK if address not in taken and address not in loopback.values()]
    chosen: dict[str, str] = {}
    for role, preferred in loopback.items():
        if preferred in taken:
            if not spares:
                pytest.skip(f"BLOCKED: no spare loopback address for the lab's {role}")
            preferred = spares.pop(0)
        chosen[role] = preferred
        taken.add(preferred)
    return LabAddresses(tuple(nameservers), chosen, SENTINEL_ADDRESS in nameservers)


def stand_in_at(stand_ins: Sequence[Running], nameservers: Sequence[str], address: str) -> Running | None:
    """The stand-in serving ``address``, or None if no nameserver is there."""
    for server_address, server in zip(nameservers, stand_ins, strict=True):
        if server_address == address:
            return server
    return None


def system_zone(answer: str) -> Zone:
    return {SYSTEM_ONLY: [("A", answer)]}


def bind_pair(address: str, port: int = 53) -> DnsPair:
    """TCP and UDP sockets bound to ``address``:``port``, for a lab that binds before giving up privilege."""
    family = socket.AF_INET6 if ipaddress.ip_address(address).version == 6 else socket.AF_INET
    tcp = socket.socket(family, socket.SOCK_STREAM)
    udp = socket.socket(family, socket.SOCK_DGRAM)
    tcp.bind((address, port))
    udp.bind((address, port))
    return tcp, udp


async def start_stand_ins(
    nameservers: Sequence[str], answer: str, *, bound: Sequence[DnsPair] | None = None
) -> list[Running]:
    """A plain-DNS stand-in on port 53 of each nameserver, answering only ``SYSTEM_ONLY`` with ``answer``."""
    pairs: Sequence[DnsPair | None] = bound if bound is not None else [None] * len(nameservers)
    return [
        await plain_server(address, system_zone(answer), port=53, bound=pair)
        for address, pair in zip(nameservers, pairs, strict=True)
    ]


def reverse_names(*addresses: str) -> frozenset[str]:
    return frozenset(ipaddress.ip_address(address).reverse_pointer for address in addresses)


def asked(stand_ins: Iterable[Running], ignore: frozenset[str] = frozenset()) -> list[str]:
    """Every name the stand-ins were asked, but those in ``ignore``."""
    return [name for server in stand_ins for name in server.log.names if name not in ignore]
