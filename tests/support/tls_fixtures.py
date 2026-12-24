"""Throwaway private CA and server certificates for HTTPS tests. Nothing here is a real credential."""

from __future__ import annotations

import datetime
import ipaddress
import ssl
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


@dataclass(frozen=True)
class TlsMaterial:
    ca_file: Path
    cert_file: Path
    key_file: Path

    def client_context(self) -> ssl.SSLContext:
        """A verifying client context that trusts only the test CA."""
        context = ssl.create_default_context(cafile=str(self.ca_file))
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        return context


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _make_ca(
    now: datetime.datetime, common_name: str = "Grenslan test CA"
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name(common_name))
        .issuer_name(_name(common_name))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )  # fmt: skip
    return ca_key, ca_cert


def make_unrelated_ca(directory: Path) -> Path:
    """Write ``unrelated-ca.pem``: a CA that issued nothing, so trusting only it must fail verification."""
    _, ca_cert = _make_ca(datetime.datetime.now(datetime.UTC), "Grenslan unrelated test CA")
    path = directory / "unrelated-ca.pem"
    path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    return path


def make_tls_material(
    directory: Path,
    *,
    hostnames: tuple[str, ...] = ("localhost",),
    ip_addresses: tuple[str, ...] = ("127.0.0.1",),
    expired: bool = False,
    not_yet_valid: bool = False,
    self_signed: bool = False,
    with_authority_key_identifier: bool = True,
) -> TlsMaterial:
    """Write a CA, a server certificate for ``hostnames`` and ``ip_addresses``, and its key.

    ``expired`` makes the server certificate's validity end an hour ago;
    ``not_yet_valid`` makes it start in an hour. ``self_signed`` signs the
    server certificate with its own key, so the CA in ``ca_file`` did not
    issue it and verification against that CA fails.

    Every certificate carries a Subject Key Identifier, and the server
    certificate an Authority Key Identifier naming its issuer's key, because
    Python's strict X.509 verification requires them. With
    ``with_authority_key_identifier=False`` the CA issues the server
    certificate without an Authority Key Identifier, as some older private CAs
    do, so strict verification refuses it.
    """
    if expired and not_yet_valid:
        raise ValueError("a certificate cannot be both expired and not yet valid")
    now = datetime.datetime.now(datetime.UTC)
    if expired:
        server_validity = (now - datetime.timedelta(hours=2), now - datetime.timedelta(hours=1))
    elif not_yet_valid:
        server_validity = (now + datetime.timedelta(hours=1), now + datetime.timedelta(hours=2))
    else:
        server_validity = (now - datetime.timedelta(minutes=5), now + datetime.timedelta(hours=1))
    ca_key, ca_cert = _make_ca(now)
    server_key = ec.generate_private_key(ec.SECP256R1())
    alt_names: list[x509.GeneralName] = [x509.DNSName(name) for name in hostnames]
    alt_names += [x509.IPAddress(ipaddress.ip_address(address)) for address in ip_addresses]
    issuer_key = server_key if self_signed else ca_key
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(hostnames[0]))
        .issuer_name(_name(hostnames[0]) if self_signed else ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(server_validity[0])
        .not_valid_after(server_validity[1])
        .add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
    )
    if with_authority_key_identifier:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False
        )
    server_cert = builder.sign(issuer_key, hashes.SHA256())
    material = TlsMaterial(directory / "ca.pem", directory / "server.pem", directory / "server.key")
    material.ca_file.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    material.cert_file.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    material.key_file.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    material.key_file.chmod(0o600)
    return material
