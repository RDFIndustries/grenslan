"""``GET /health``: whether the service's providers serve (TC-064).

The path answers without a credential, with what a container health check or
an installer needs and nothing that describes the deployment: a status and
whether search is served. A caller whose credential holds the ``health``
permission also gets each configured instance by name with its state. Neither
form carries an endpoint, an implementation name, a reason or an error.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import ssl
from collections.abc import Callable
from pathlib import Path
from typing import Any

from grenslan.providers.runtime import ProviderSet
from grenslan.server.tls import HYBRID_GROUPS

HEALTH_PATH = "/health"
MAX_ANSWER_BYTES = 65536
_WILDCARDS = {"0.0.0.0": "127.0.0.1", "::": "::1"}  # noqa: S104 - listening addresses, mapped to loopback

_SERVING = frozenset({"ready", "degraded"})
_STARTING = frozenset({"uninitialized", "initializing"})

HealthReport = Callable[[bool], dict[str, Any]]
"""Builds the body; the argument says whether instance states are included."""


def provider_health(providers: ProviderSet) -> HealthReport:
    """The report of ``providers``, read from the states the service already holds; no provider is called."""

    def report(detailed: bool) -> dict[str, Any]:
        states = providers.states()
        if any(state in _SERVING for state in states.values()):
            status = "serving"
        elif any(state in _STARTING for state in states.values()):
            status = "starting"
        else:
            status = "unavailable"
        body: dict[str, Any] = {"status": status, "search": bool(providers.eligible("search", "search.query"))}
        if detailed:
            body["providers"] = [{"name": name, "state": state} for name, state in sorted(states.items())]
        return body

    return report


class HealthUnknown(Exception):
    """The running service could not be asked, or did not answer as the contract says."""


def ask_service(listen_host: str, port: int, certificate_file: Path, host_name: str, timeout: float) -> dict[str, Any]:
    """Ask the service listening in this container for its health, without a credential.

    The listener must present exactly the configured certificate: the
    connection is refused unless the certificate it shows is the first one in
    ``certificate_file`` and is within its validity. The name is not compared,
    because a certificate need not name the loopback address. ``host_name`` is
    sent as the ``Host`` value and must be one the ingress allows.
    """
    try:
        pem = certificate_file.read_text(encoding="ascii")
        end = "-----END CERTIFICATE-----"
        expected = ssl.PEM_cert_to_DER_cert(pem[: pem.index(end) + len(end)])
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.set_groups(HYBRID_GROUPS)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_REQUIRED
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        context.load_verify_locations(cadata=pem)
    except (OSError, ValueError, ssl.SSLError) as error:
        raise HealthUnknown(f"the configured certificate cannot be used ({type(error).__name__})") from error
    address = _WILDCARDS.get(listen_host, listen_host)
    connection = http.client.HTTPSConnection(address, port, timeout=timeout, context=context)
    try:
        connection.connect()
        if connection.sock.getpeercert(binary_form=True) != expected:
            raise HealthUnknown("the listener did not present the configured certificate")
        connection.putrequest("GET", HEALTH_PATH, skip_host=True)
        connection.putheader("Host", _authority(host_name, port))
        connection.endheaders()
        response = connection.getresponse()
        answer = response.read(MAX_ANSWER_BYTES + 1)
        if response.status != 200 or len(answer) > MAX_ANSWER_BYTES:
            raise HealthUnknown(f"the service answered with status {response.status}")
        body = json.loads(answer)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise HealthUnknown(f"the service did not answer ({type(error).__name__})") from error
    finally:
        connection.close()
    if not isinstance(body, dict) or body.get("status") not in {"serving", "starting", "unavailable"}:
        raise HealthUnknown("the service's answer is not a health report")
    return body


def _authority(name: str, port: int) -> str:
    try:
        bracketed = isinstance(ipaddress.ip_address(name), ipaddress.IPv6Address)
    except ValueError:
        bracketed = False
    return f"[{name}]:{port}" if bracketed else f"{name}:{port}"
