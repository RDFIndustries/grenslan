"""Disposable preflight spike S3: connection-pool isolation between consumer contexts.

Not Grenslan service code or conformance evidence. Measures whether one
OutboundClient reuses a pooled connection opened for one consumer context or
credential for another, and what the two isolation options cost over TLS: a
pool per (application, user, credential) context, or a fresh pool per
invocation. Runs on loopback only, with throwaway TLS material.

Usage: python pool_isolation_spike.py
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anyio
from tls_fixtures import make_tls_material

from grenslan.network.client import Credential, OutboundClient
from grenslan.network.policy import NetworkPolicy

REQUESTS = 200


class KeepAlive(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # otherwise delayed ACKs dominate every keep-alive request
    peers: list[int] = []

    def do_GET(self) -> None:
        type(self).peers.append(self.client_address[1])
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format: str, *args: object) -> None:
        pass


async def main() -> dict[str, object]:
    import ssl

    work = Path(tempfile.mkdtemp(prefix="grenslan-s3-"))
    tls = make_tls_material(work, hostnames=("origin.test",))
    server = ThreadingHTTPServer(("127.0.0.1", 0), KeepAlive)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(tls.cert_file), str(tls.key_file))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    url = f"https://origin.test:{port}/"
    policy = NetworkPolicy.from_scope({
        "destinations": [{"scheme": "https", "host": "origin.test", "port": port, "allow_private_address": True}],
        "public_web": False, "allow_outbound_http": False,
    })

    async def resolver(host: str, port: int) -> list[str]:
        return ["127.0.0.1"]

    def client() -> OutboundClient:
        return OutboundClient(policy, resolver=resolver, ssl_context=tls.client_context())

    results: dict[str, object] = {}
    credential_a = Credential(f"https://origin.test:{port}", [("Authorization", "Bearer context-a")])
    async with client() as shared:
        await shared.request("GET", url, timeout=5, credential=credential_a)
        await shared.request("GET", url, timeout=5)
    results["shared_client_two_contexts"] = {
        "client_ports": KeepAlive.peers[:], "connection_reused": len(set(KeepAlive.peers)) == 1,
    }

    KeepAlive.peers.clear()
    started = time.monotonic()
    async with client() as per_context:
        for _ in range(REQUESTS):
            await per_context.request("GET", url, timeout=5)
    per_context_seconds = time.monotonic() - started
    per_context_connections = len(set(KeepAlive.peers))

    KeepAlive.peers.clear()
    started = time.monotonic()
    for _ in range(REQUESTS):
        async with client() as per_invocation:
            await per_invocation.request("GET", url, timeout=5)
    per_invocation_seconds = time.monotonic() - started
    results["cost_over_tls"] = {
        "requests": REQUESTS,
        "pool_per_context_ms_per_request": round(per_context_seconds / REQUESTS * 1000, 2),
        "pool_per_context_connections": per_context_connections,
        "pool_per_invocation_ms_per_request": round(per_invocation_seconds / REQUESTS * 1000, 2),
        "pool_per_invocation_connections": len(set(KeepAlive.peers)),
    }
    server.shutdown()
    server.server_close()
    for path in work.iterdir():
        path.unlink()
    work.rmdir()
    return results


if __name__ == "__main__":
    print(json.dumps(anyio.run(main), indent=2))
