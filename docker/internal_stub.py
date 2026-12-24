"""An organization's internal services for docker/profiles-test.sh: a SearXNG instance and two internal sites.

Usage: python -I internal_stub.py CERTIFICATE KEY [GROUPS]

Serves HTTPS on port 443 for every name the test's network gives it, offering the OpenSSL key-exchange GROUPS
(colon-separated; OpenSSL's defaults when omitted), so docker/transport-test.sh can run one server that supports a
hybrid group and one that supports only classical groups. As ``searxng.internal.example`` it answers
SearXNG's ``/healthz`` and a JSON ``/search``; as ``docs.internal.example`` it serves one report page; any other
name gets a page too, so a refusal by Grenslan is the only reason a client would not reach it. Each request is
logged as ``request <host> <method> <path> <group>``, the last being the key-exchange group the connection
negotiated, so the test can tell which hosts were contacted and how.
"""

from __future__ import annotations

import json
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RESULTS = {
    "query": "quarterly report",
    "number_of_results": 1,
    "results": [
        {
            "url": "https://docs.internal.example/report",
            "title": "Internal quarterly report",
            "content": "The quarterly report of the internal research group.",
            "engine": "duckduckgo",
            "engines": ["duckduckgo"],
            "category": "general",
            "score": 1.0,
        }
    ],
    "answers": [],
    "corrections": [],
    "infoboxes": [],
    "suggestions": [],
    "unresponsive_engines": [],
}
REPORT = (
    b"<!doctype html><html><head><title>Internal quarterly report</title></head><body><main>"
    b"<h1>Internal quarterly report</h1><p>Internal quarterly report: every reading was within range.</p>"
    b"</main></body></html>"
)


class Handler(BaseHTTPRequestHandler):
    def _answer(self, status: int, content_type: str, body: bytes) -> None:
        host = (self.headers.get("Host") or "").split(":")[0]
        group = self.connection.group() if isinstance(self.connection, ssl.SSLSocket) else None
        print(f"request {host} {self.command} {self.path} {group}", flush=True)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._answer(200, "text/plain", b"OK")
        else:
            self._answer(200, "text/html; charset=utf-8", REPORT)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._answer(200, "application/json", json.dumps(RESULTS).encode())

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)  # noqa: S104 - an isolated test network
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(sys.argv[1], sys.argv[2])
    if len(sys.argv) > 3:
        context.set_groups(sys.argv[3])
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
