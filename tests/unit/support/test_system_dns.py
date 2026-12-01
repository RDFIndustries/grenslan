"""Where a resolver lab places its servers, given the system resolver's nameservers."""

from __future__ import annotations

from pathlib import Path

import pytest
from system_dns import SENTINEL_ADDRESS, plan_lab, system_nameservers

PREFERRED = {"dot": "127.0.0.2", "doh": "127.0.0.3", "customer": "127.0.0.53", "wrong": "127.0.0.4"}
ORIGINS = {"9.9.9.10": "public origin", "10.0.0.5": "private origin"}


def test_servers_keep_their_preferred_addresses_when_no_nameserver_holds_them() -> None:
    at = plan_lab(PREFERRED, ORIGINS, ["8.8.8.8", "1.1.1.1"])
    assert dict(at.loopback) == PREFERRED
    assert at.sentinel_is_stand_in is False
    assert at.sentinel_addresses == [SENTINEL_ADDRESS]


def test_a_server_moves_off_a_nameserver_address() -> None:
    at = plan_lab(PREFERRED, ORIGINS, ["127.0.0.53"])
    assert at["customer"] != "127.0.0.53"
    assert at["customer"].startswith("127.")
    assert {role: at[role] for role in ("dot", "doh", "wrong")} == {
        "dot": "127.0.0.2",
        "doh": "127.0.0.3",
        "wrong": "127.0.0.4",
    }
    addresses = [*at.loopback.values(), *at.nameservers, SENTINEL_ADDRESS]
    assert len(addresses) == len(set(addresses))


def test_a_moved_server_does_not_take_another_servers_preferred_address() -> None:
    at = plan_lab(PREFERRED, ORIGINS, ["127.0.0.2", "127.0.0.3"])
    assert at["dot"] not in {"127.0.0.2", "127.0.0.3", "127.0.0.53", "127.0.0.4"}
    assert at["doh"] not in {"127.0.0.2", "127.0.0.3", "127.0.0.53", "127.0.0.4", at["dot"]}
    assert at["customer"] == "127.0.0.53"


def test_a_nameserver_at_127_0_0_1_is_also_the_sentinel() -> None:
    at = plan_lab(PREFERRED, ORIGINS, ["127.0.0.1"])
    assert at.sentinel_is_stand_in is True
    assert at.sentinel_addresses == []
    assert dict(at.loopback) == PREFERRED


def test_without_a_nameserver_the_glibc_fallback_is_also_the_sentinel(tmp_path: Path) -> None:
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("# no nameserver\nsearch example.com\n")
    nameservers = system_nameservers(resolv)
    assert nameservers == ["127.0.0.1"]
    assert plan_lab(PREFERRED, ORIGINS, nameservers).sentinel_is_stand_in is True


def test_the_first_three_distinct_nameservers_are_read(tmp_path: Path) -> None:
    resolv = tmp_path / "resolv.conf"
    lines = ["nameserver 8.8.8.8", "nameserver not-an-address", "nameserver 8.8.8.8", "nameserver ::1"]
    resolv.write_text("\n".join([*lines, "nameserver 1.1.1.1", "nameserver 9.9.9.9", ""]))
    assert system_nameservers(resolv) == ["8.8.8.8", "::1", "1.1.1.1"]


def test_a_nameserver_at_an_origin_address_is_blocked() -> None:
    with pytest.raises(pytest.skip.Exception, match=r"BLOCKED: .*10\.0\.0\.5 \(the lab's private origin\)"):
        plan_lab(PREFERRED, ORIGINS, ["10.0.0.5"])
