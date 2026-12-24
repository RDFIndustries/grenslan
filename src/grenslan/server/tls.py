"""Directly served TLS for every consumer-facing listener (AD-428, Revision 17).

The endpoint accepts only TLS 1.3 with a hybrid post-quantum key exchange:
X25519MLKEM768, SecP256r1MLKEM768 or SecP384r1MLKEM1024, preferred in that order
among the key shares a client sends. Classical-only groups, pure ML-KEM and TLS 1.2 are refused. A
client that offers a classical group first and a hybrid group later completes on
the hybrid group after a HelloRetryRequest. No setting relaxes this: when the
TLS library cannot select the hybrid groups the service refuses to start.
Compression and renegotiation are disabled. Certificate and key files are read
at startup; an unusable pair stops the service rather than admitting traffic.
"""

from __future__ import annotations

import ssl
from pathlib import Path

HYBRID_GROUPS = "X25519MLKEM768:SecP256r1MLKEM768:SecP384r1MLKEM1024"


class TlsConfigError(ValueError):
    """The configured certificate or private key cannot be used."""


def server_ssl_context(cert_file: Path, key_file: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.options |= ssl.OP_NO_COMPRESSION | ssl.OP_NO_RENEGOTIATION | ssl.OP_CIPHER_SERVER_PREFERENCE
    try:
        context.set_groups(HYBRID_GROUPS)
    except ssl.SSLError, ValueError:
        raise TlsConfigError(
            f"the TLS library ({ssl.OPENSSL_VERSION}) cannot provide a hybrid post-quantum key exchange"
        ) from None
    if not cert_file.is_file():
        raise TlsConfigError("TLS certificate file is not readable")
    if not key_file.is_file():
        raise TlsConfigError("TLS private key file is not readable")
    try:
        context.load_cert_chain(certfile=cert_file, keyfile=key_file)
    except OSError, ssl.SSLError:
        raise TlsConfigError("TLS certificate and private key cannot be loaded as a matching pair") from None
    return context
