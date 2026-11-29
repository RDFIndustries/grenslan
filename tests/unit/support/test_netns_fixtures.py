"""The private network namespace harness used for boundary tests on non-loopback addresses."""

from __future__ import annotations

import errno
import os
import socket
import subprocess
import time

import netns_fixtures
import pytest
from netns_fixtures import NamespaceError, run_in_namespace
from network_fixtures import sentinel


def local_addresses() -> list[str]:
    output = subprocess.run(
        ["ip", "-o", "addr", "show", "dev", "lo"],  # noqa: S607 - iproute2 from PATH, as the harness uses it
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.split()[3].split("/")[0] for line in output.stdout.splitlines()]


def _connect(endpoint: tuple[str, int]) -> None:
    family = socket.AF_INET6 if ":" in endpoint[0] else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(endpoint)


def test_body_runs_with_the_requested_addresses() -> None:
    found = run_in_namespace(["10.0.0.5", "fd00:ec2::254"], lambda: sorted(local_addresses()))
    assert "10.0.0.5" in found
    assert "fd00:ec2::254" in found


def _contact_metadata_sentinel() -> int:
    with sentinel(("169.254.169.254",)) as watch:
        _connect(watch.endpoint("169.254.169.254"))
        return len(watch.assert_contacted("169.254.169.254"))


def test_sentinel_on_a_private_address_records_a_contact() -> None:
    assert run_in_namespace(["169.254.169.254"], _contact_metadata_sentinel) == 1


def _sentinel_port() -> int:
    with sentinel(("9.9.9.9",), port=443) as watch:
        _connect(watch.endpoint("9.9.9.9"))
        watch.assert_contacted("9.9.9.9")
        return watch.endpoint("9.9.9.9")[1]


def test_port_443_can_be_bound_in_the_namespace() -> None:
    assert run_in_namespace(["9.9.9.9"], _sentinel_port) == 443


def _off_host_errno() -> str:
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=1).close()
    except OSError as error:
        return errno.errorcode.get(error.errno or 0, str(error))
    return "connected"


def test_namespace_has_no_route_off_the_host() -> None:
    assert run_in_namespace([], _off_host_errno) in {"ENETUNREACH", "EHOSTUNREACH"}


def _raise() -> None:
    raise RuntimeError("boom")


def test_namespace_body_error_fails_the_test() -> None:
    with pytest.raises(NamespaceError, match="boom"):
        run_in_namespace([], _raise)


def test_namespace_child_that_exits_early_fails_the_test() -> None:
    with pytest.raises(NamespaceError, match="exit"):
        run_in_namespace([], lambda: os._exit(3))


def test_namespace_body_that_hangs_fails_in_time() -> None:
    started = time.monotonic()
    with pytest.raises(NamespaceError, match="timed out"):
        run_in_namespace([], lambda: time.sleep(30), timeout=2)
    assert time.monotonic() - started < 10


def test_namespace_unavailable_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(flags: int) -> None:
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(os, "unshare", refuse)
    with pytest.raises(pytest.skip.Exception, match=r"^BLOCKED:"):
        run_in_namespace([], lambda: None)


def test_skip_inside_the_namespace_skips_the_test() -> None:
    with pytest.raises(pytest.skip.Exception, match=r"^BLOCKED: inner"):
        run_in_namespace([], lambda: pytest.skip("BLOCKED: inner"))


def test_sentinel_guard_is_unchanged_outside_the_namespace() -> None:
    assert not netns_fixtures.in_private_namespace()
    with pytest.raises(ValueError, match="loopback"), sentinel(("10.0.0.5",)):
        pass


def test_sentinel_listens_on_a_chosen_port() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    with sentinel(("127.0.0.1",), port=free) as watch:
        assert watch.endpoint("127.0.0.1") == ("127.0.0.1", free)
        watch.assert_untouched()


def _scoped_sentinel() -> int:
    with sentinel(("fe80::5%lo",), port=443) as watch:
        watch.assert_untouched()
        return watch.endpoint("fe80::5%lo")[1]


def test_sentinel_accepts_a_scoped_link_local_address() -> None:
    assert run_in_namespace(["fe80::5"], _scoped_sentinel) == 443
