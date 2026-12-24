"""The connection sentinel used to prove that a network boundary was or was not crossed."""

from __future__ import annotations

import socket

import network_fixtures
import pytest
from network_fixtures import sentinel


def _connect(endpoint: tuple[str, int], payload: bytes = b"") -> None:
    family = socket.AF_INET6 if ":" in endpoint[0] else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(endpoint)
        if payload:
            client.sendall(payload)


def test_untouched_when_nothing_connects() -> None:
    with sentinel(("127.0.0.1", "127.0.0.2")) as watch:
        watch.assert_untouched()
        assert watch.contacts == []


def test_records_a_tcp_connection_and_its_first_bytes() -> None:
    with sentinel(("127.0.0.1", "127.0.0.2")) as watch:
        _connect(watch.endpoint("127.0.0.2"), b"GET / HTTP/1.1\r\n")
        contacts = watch.assert_contacted("127.0.0.2")
        assert len(contacts) == 1
        assert contacts[0].first_bytes.startswith(b"GET /")
        assert contacts[0].local[0] == "127.0.0.2"
        assert contacts[0].transport == "tcp"
        with pytest.raises(AssertionError, match=r"127\.0\.0\.2"):
            watch.assert_untouched()


def test_records_a_connection_that_sends_nothing() -> None:
    with sentinel() as watch:
        _connect(watch.endpoint("127.0.0.1"))
        contacts = watch.assert_contacted("127.0.0.1")
        assert [contact.first_bytes for contact in contacts] == [b""]


def test_records_udp_datagrams() -> None:
    with sentinel(udp=True) as watch:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.sendto(b"x", watch.endpoint("127.0.0.1", "udp"))
        contacts = watch.assert_contacted("127.0.0.1", "udp")
        assert [(c.transport, c.first_bytes) for c in contacts] == [("udp", b"x")]


def test_untouched_fails_when_a_listener_is_closed() -> None:
    """A dead listener cannot be contacted, so "untouched" would be a false pass; it must fail instead."""
    with sentinel(("127.0.0.1", "127.0.0.2")) as watch:
        watch._close_listener("127.0.0.1")
        with pytest.raises(AssertionError, match="not listening"):
            watch.assert_untouched()


def test_rejects_a_non_loopback_address() -> None:
    with pytest.raises(ValueError, match="loopback"), sentinel(("10.0.0.1",)):
        pass


def test_ipv6_sentinel_records_on_loopback() -> None:
    with sentinel(("::1",)) as watch:
        _connect(watch.endpoint("::1"), b"hello")
        assert [c.first_bytes for c in watch.assert_contacted("::1")] == [b"hello"]


def test_ipv6_sentinel_is_blocked_without_ipv6_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network_fixtures, "ipv6_loopback_available", lambda: False)
    with pytest.raises(pytest.skip.Exception, match=r"^BLOCKED:"), sentinel(("::1",)):
        pass


def test_untouched_fails_when_a_contact_was_lost_to_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A connection the listener accepted but could not record must not leave the sentinel looking untouched."""
    original = network_fixtures._Listener._accept

    def accept_then_fail(self: network_fixtures._Listener) -> None:
        connection, _ = self.socket.accept()
        connection.close()
        monkeypatch.setattr(network_fixtures._Listener, "_accept", original)
        raise OSError(24, "Too many open files")

    with sentinel() as watch:
        monkeypatch.setattr(network_fixtures._Listener, "_accept", accept_then_fail)
        _connect(watch.endpoint("127.0.0.1"), b"lost")
        with pytest.raises(AssertionError, match="error"):
            watch.assert_untouched()
