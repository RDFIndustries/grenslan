"""Certificate variants of the test TLS material: several names, and each kind of bad certificate."""

from __future__ import annotations

import datetime
import socket
import ssl
from pathlib import Path

import pytest
from cryptography import x509
from outbound_fixtures import fixture_server

from tls_fixtures import TlsMaterial, make_tls_material, make_unrelated_ca


def handshake(material: TlsMaterial, server_hostname: str, cafile: Path | None = None) -> set[tuple[str, str]]:
    """Complete a verifying handshake and return the peer certificate's subject alternative names."""
    context = ssl.create_default_context(cafile=str(cafile or material.ca_file))
    with (
        fixture_server(material) as server,
        socket.create_connection(("127.0.0.1", server.port), timeout=5) as raw,
        context.wrap_socket(raw, server_hostname=server_hostname) as tls,
    ):
        peer = tls.getpeercert()
    assert peer is not None
    names: set[tuple[str, str]] = set()
    for entry in peer["subjectAltName"]:
        names.add((str(entry[0]), str(entry[1])))
    return names


def test_certificate_covers_every_requested_name(tmp_path: Path) -> None:
    material = make_tls_material(tmp_path, hostnames=("a.test", "b.test"), ip_addresses=("127.0.0.1", "::1"))
    handshake(material, "a.test")
    assert handshake(material, "b.test") == {
        ("DNS", "a.test"),
        ("DNS", "b.test"),
        ("IP Address", "127.0.0.1"),
        ("IP Address", "0:0:0:0:0:0:0:1"),
    }


@pytest.mark.parametrize(
    ("variant", "verify_code"),
    [("expired", 10), ("not_yet_valid", 9), ("self_signed", 18), ("wrong_hostname", 62), ("unrelated_ca", 20)],
)
def test_bad_certificate_is_refused(tmp_path: Path, variant: str, verify_code: int) -> None:
    material = make_tls_material(
        tmp_path,
        hostnames=("a.test",),
        expired=variant == "expired",
        not_yet_valid=variant == "not_yet_valid",
        self_signed=variant == "self_signed",
    )
    hostname = "c.test" if variant == "wrong_hostname" else "a.test"
    cafile = make_unrelated_ca(tmp_path) if variant == "unrelated_ca" else None
    with pytest.raises(ssl.SSLCertVerificationError) as refused:
        handshake(material, hostname, cafile)
    assert refused.value.verify_code == verify_code


def test_expired_and_not_yet_valid_together_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="expired"):
        make_tls_material(tmp_path, expired=True, not_yet_valid=True)


def test_default_material_is_unchanged(tmp_path: Path) -> None:
    material = make_tls_material(tmp_path)
    cert = x509.load_pem_x509_certificate(material.cert_file.read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert [str(n.value) for n in names] == ["localhost", "127.0.0.1"]
    now = datetime.datetime.now(datetime.UTC)
    assert cert.not_valid_before_utc <= now <= cert.not_valid_after_utc
    handshake(material, "localhost")
