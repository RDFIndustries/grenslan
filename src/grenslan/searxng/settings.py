"""SearXNG settings generated from Grenslan configuration; never edited by hand (SEARXNG-EGRESS.md S3).

The output is JSON, which SearXNG reads as YAML, so no configured value can
change the document's structure. It keeps only the configured engines
(``use_default_settings.engines.keep_only``: other engines are not loaded at
all), replaces the plugin list with an empty one (nothing downloads at
start), serves the JSON format only, turns off the limiter, image proxy and
metrics, and sends all outgoing requests to the confined process's relay.
HTTP/2 stays on: SearXNG presents a browser's TLS and HTTP fingerprint to the
engines that expect one, and a browser's TLS handshake followed by HTTP/1.1 is
not what any browser sends.

``contact_url`` is the operator's ``search.contact_url`` (PC-013). It becomes
``general.contact_url``, which SearXNG appends to its own User-Agent
(``SearXNG/<version> <value>``). Every configured engine that sends that
User-Agent carries it; in the bundled 2026.12.1 build these are
``wikipedia``, ``wikidata``, ``base``, ``sourcehut``, ``photon``, ``marginalia``,
``readerfunded``, ``unsplash``, ``archlinux`` and ``mwmbl``, and
``openstreetmap`` on its Wikidata queries; ``keenable`` sends the same
text in an ``X-Keenable-Title`` header. Wikipedia, Wikidata and OpenStreetMap are not loaded without it.
It is set only when configured: Grenslan never supplies a contact value of
its own.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

ENGINE_NAME = re.compile(r"^[a-z0-9][a-z0-9 ._-]{0,63}$")
# The configuration schema's rule for search.contact_url: printable ASCII and space, because it is
# sent in an HTTP header.
CONTACT_VALUE = re.compile(r"^[\x20-\x7e]{1,512}$")


def render_settings(
    *,
    engines: Sequence[str],
    secret_key: str,
    relay_port: int,
    request_timeout: float,
    max_request_timeout: float,
    contact_url: str | None = None,
) -> str:
    if not engines:
        raise ValueError("at least one engine is required")
    for name in engines:
        if not ENGINE_NAME.fullmatch(name):
            raise ValueError(f"invalid engine name {name!r}")
    if len(set(engines)) != len(engines):
        raise ValueError("engine names must be unique")
    if not 0 < request_timeout <= max_request_timeout:
        raise ValueError("request_timeout must be positive and at most max_request_timeout")
    general: dict[str, object] = {"enable_metrics": False}
    if contact_url is not None:
        if not CONTACT_VALUE.fullmatch(contact_url):
            raise ValueError("the contact value must be 1 to 512 printable ASCII characters")
        general["contact_url"] = contact_url
    settings = {
        "use_default_settings": {"engines": {"keep_only": list(engines)}},
        "general": general,
        "server": {
            "secret_key": secret_key,
            "limiter": False,
            "public_instance": False,
            "image_proxy": False,
            "method": "GET",
        },
        "search": {"formats": ["json"]},
        "plugins": {},
        "outgoing": {
            "request_timeout": request_timeout,
            "max_request_timeout": max_request_timeout,
            "enable_http2": True,
            "verify": True,
            "proxies": {"all://": [f"http://127.0.0.1:{relay_port}"]},
        },
    }
    return json.dumps(settings, indent=2) + "\n"
