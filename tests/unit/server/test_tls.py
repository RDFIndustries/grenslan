"""Directly served TLS configuration (AD-428, F03)."""

from __future__ import annotations

import ssl
from pathlib import Path

import pytest

from grenslan.server.tls import HYBRID_GROUPS, TlsConfigError, server_ssl_context

from tls_fixtures import TlsMaterial, make_tls_material

pytestmark = pytest.mark.gate("F-G03")


def test_context_requires_tls_1_3(tmp_path: Path) -> None:
    material = make_tls_material(tmp_path)
    context = server_ssl_context(material.cert_file, material.key_file)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_3


def _handshake(server_context: ssl.SSLContext, client_context: ssl.SSLContext) -> tuple[str | None, str | None]:
    """Run a loopback handshake in memory; return the client- and server-side key exchange group."""
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(to_server, to_client, server_hostname="localhost")
    server = server_context.wrap_bio(to_client, to_server, server_side=True)
    pending = [client, server]
    for _ in range(50):
        for side in list(pending):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
            pending.remove(side)
        if not pending:
            return client.group(), server.group()
    raise AssertionError("handshake did not complete")


def _client(material: TlsMaterial, groups: str | None = None) -> ssl.SSLContext:
    context = material.client_context()
    if groups is not None:
        context.set_groups(groups)
    return context


@pytest.fixture
def server(tmp_path: Path) -> tuple[TlsMaterial, ssl.SSLContext]:
    material = make_tls_material(tmp_path)
    return material, server_ssl_context(material.cert_file, material.key_file)


def test_hybrid_groups_are_listed_in_preference_order() -> None:
    assert HYBRID_GROUPS == "X25519MLKEM768:SecP256r1MLKEM768:SecP384r1MLKEM1024"


@pytest.mark.parametrize("group", HYBRID_GROUPS.split(":"))
def test_each_hybrid_group_is_accepted(server: tuple[TlsMaterial, ssl.SSLContext], group: str) -> None:
    material, context = server
    assert _handshake(context, _client(material, group)) == (group, group)


def test_x25519mlkem768_is_preferred(server: tuple[TlsMaterial, ssl.SSLContext]) -> None:
    material, context = server
    client = _client(material, "*SecP256r1MLKEM768:*X25519MLKEM768")
    assert _handshake(context, client) == ("X25519MLKEM768", "X25519MLKEM768")


def test_a_client_offering_classical_first_completes_on_hybrid(server: tuple[TlsMaterial, ssl.SSLContext]) -> None:
    material, context = server
    assert _handshake(context, _client(material, "X25519:X25519MLKEM768")) == ("X25519MLKEM768", "X25519MLKEM768")


@pytest.mark.parametrize("group", ["X25519", "secp256r1", "MLKEM768"])
def test_classical_and_pure_ml_kem_clients_are_refused(server: tuple[TlsMaterial, ssl.SSLContext], group: str) -> None:
    material, context = server
    with pytest.raises(ssl.SSLError):
        _handshake(context, _client(material, group))


def test_a_tls_1_2_client_is_refused(server: tuple[TlsMaterial, ssl.SSLContext]) -> None:
    material, context = server
    client = _client(material)
    client.minimum_version = ssl.TLSVersion.TLSv1_2
    client.maximum_version = ssl.TLSVersion.TLSv1_2
    with pytest.raises(ssl.SSLError):
        _handshake(context, client)


def test_a_refused_handshake_leaves_the_context_usable(server: tuple[TlsMaterial, ssl.SSLContext]) -> None:
    material, context = server
    with pytest.raises(ssl.SSLError):
        _handshake(context, _client(material, "X25519"))
    assert _handshake(context, _client(material, "X25519MLKEM768")) == ("X25519MLKEM768", "X25519MLKEM768")


def test_a_runtime_without_hybrid_groups_fails_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    material = make_tls_material(tmp_path)

    def refuse(self: ssl.SSLContext, groups: str) -> None:
        raise ssl.SSLError("no such group")

    monkeypatch.setattr(ssl.SSLContext, "set_groups", refuse)
    with pytest.raises(TlsConfigError) as raised:
        server_ssl_context(material.cert_file, material.key_file)
    assert ssl.OPENSSL_VERSION in str(raised.value)
    assert "hybrid post-quantum" in str(raised.value)


def test_context_disables_compression_and_renegotiation(tmp_path: Path) -> None:
    material = make_tls_material(tmp_path)
    context = server_ssl_context(material.cert_file, material.key_file)
    assert context.options & ssl.OP_NO_COMPRESSION
    assert context.options & ssl.OP_NO_RENEGOTIATION


def test_missing_certificate_fails_startup(tmp_path: Path) -> None:
    material = make_tls_material(tmp_path)
    with pytest.raises(TlsConfigError, match="certificate"):
        server_ssl_context(tmp_path / "absent.pem", material.key_file)


def test_mismatched_key_fails_startup(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = make_tls_material(tmp_path / "a")
    second = make_tls_material(tmp_path / "b")
    with pytest.raises(TlsConfigError):
        server_ssl_context(first.cert_file, second.key_file)
