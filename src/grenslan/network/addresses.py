"""Classification of IP addresses for outbound connections.

Only globally routable unicast addresses are public. IPv6 forms that carry an
IPv4 address (IPv4-mapped, IPv4-compatible, IPv4-translated, NAT64, 6to4,
Teredo) are judged by the embedded address too, so ``::ffff:127.0.0.1`` or
``64:ff9b::a9fe:a9fe`` cannot reach loopback or cloud metadata.

The deprecated IPv4-compatible (``::/96``, RFC 4291 2.5.5.1) and site-local
(``fec0::/10``, RFC 3879) ranges, and the IPv4-translated range used only
inside SIIT translators (``::ffff:0:0:0/96``, RFC 2765), are never public,
whatever address they carry: Python's ``is_global`` accepts them, and a host
with a tunnel or translator route could carry them to an internal address.
"""

from __future__ import annotations

import ipaddress

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

NAT64 = ipaddress.ip_network("64:ff9b::/96")
IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
IPV4_TRANSLATED = ipaddress.ip_network("::ffff:0:0:0/96")
NEVER_PUBLIC = (IPV4_COMPATIBLE, IPV4_TRANSLATED, ipaddress.ip_network("fec0::/10"))
# Cloud instance metadata services. Never reachable, whatever a scope allows.
METADATA = frozenset({ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254")})


def embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address in NAT64 or address in IPV4_TRANSLATED:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    # ``::`` and ``::1`` are the unspecified and loopback addresses, not IPv4-compatible ones.
    if address in IPV4_COMPATIBLE and int(address) > 1:
        return ipaddress.IPv4Address(int(address))
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    return None


def _related(address: IPAddress) -> list[IPAddress]:
    inner = embedded_ipv4(address) if isinstance(address, ipaddress.IPv6Address) else None
    return [address] if inner is None else [address, inner]


def never_reachable(address: IPAddress) -> bool:
    """Metadata, unspecified, multicast and broadcast addresses: denied even to private destinations."""
    return any(
        candidate in METADATA
        or candidate.is_unspecified
        or candidate.is_multicast
        or candidate == ipaddress.IPv4Address("255.255.255.255")
        for candidate in _related(address)
    )


def address_permitted(address: IPAddress) -> bool:
    """True only for a public unicast address."""
    if isinstance(address, ipaddress.IPv6Address) and any(address in network for network in NEVER_PUBLIC):
        return False
    return not never_reachable(address) and all(candidate.is_global for candidate in _related(address))
