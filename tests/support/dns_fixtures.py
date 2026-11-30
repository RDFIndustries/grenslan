"""DNS test fixtures: zones answered from memory, and loopback DNS servers.

A zone maps a name to its records, ``(rdtype, value)`` or
``(rdtype, value, ttl)``. Answers follow CNAMEs inside the zone, as a
recursive resolver does, so one response can carry a whole alias chain. Every
fixture records the names it was asked, so tests can show which resolver saw
which query.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.rrset

Record = tuple[str, str] | tuple[str, str, int]
Zone = dict[str, list[Record]]

DEFAULT_TTL = 60
_MAX_CHAIN = 16


@dataclass
class Log:
    names: list[str] = field(default_factory=list)


def answer(wire: bytes, zone: Zone, log: Log) -> bytes:
    """The response to the query in ``wire`` from ``zone``, recording the name asked."""
    query = dns.message.from_wire(wire)
    question = query.question[0]
    name = question.name.to_text(omit_final_dot=True).lower()
    log.names.append(name)
    response = dns.message.make_response(query)
    if name not in zone:
        response.set_rcode(dns.rcode.NXDOMAIN)
        return response.to_wire()
    owner = name
    for _ in range(_MAX_CHAIN):
        records = zone.get(owner, [])
        target = None
        for record in records:
            rdtype, value = record[0], record[1]
            ttl = record[2] if len(record) == 3 else DEFAULT_TTL  # (rdtype, value, ttl)
            if rdtype == "CNAME":
                response.answer.append(dns.rrset.from_text(owner + ".", ttl, "IN", "CNAME", value))
                target = value.rstrip(".").lower()
            elif dns.rdatatype.from_text(rdtype) == question.rdtype:
                response.answer.append(dns.rrset.from_text(owner + ".", ttl, "IN", rdtype, value))
        if target is None or target not in zone:
            break
        owner = target
    return response.to_wire()


class ZoneTransport:
    """A resolver transport answering from a zone in memory, for resolver unit tests."""

    def __init__(self, zone: Zone, *, reply: Callable[[bytes], bytes] | None = None) -> None:
        self.zone = zone
        self.log = Log()
        self.closed = False
        self.failure: BaseException | None = None
        self._reply = reply

    async def exchange(self, wire: bytes) -> bytes:
        if self.failure is not None:
            name = dns.message.from_wire(wire).question[0].name.to_text(omit_final_dot=True).lower()
            self.log.names.append(name)
            raise self.failure
        if self._reply is not None:
            return self._reply(wire)
        return answer(wire, self.zone, self.log)

    async def aclose(self) -> None:
        self.closed = True
