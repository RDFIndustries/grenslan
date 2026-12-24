"""A stand-in model server speaking Ollama's chat API or an OpenAI-compatible one, on loopback.

Replies are scripted in order; once the script is used up, every chat request
gets ``default``. Each chat request is recorded in ``chats`` with its body, so a
test can assert exactly what was sent, or that nothing was. ``max_in_flight``
is the largest number of chat requests the server was answering at once.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from outbound_fixtures import Generated, Routes, SeenRequest, fixture_server

from tls_fixtures import TlsMaterial

Api = Literal["ollama", "openai"]
CHAT_PATHS = {"ollama": "/api/chat", "openai": "/v1/chat/completions"}
HEALTH_PATHS = {"ollama": "/api/version", "openai": "/v1/models"}


@dataclass(frozen=True)
class Reply:
    """One scripted answer to a chat request. Build one with the class methods."""

    kind: str
    content: str = ""
    model: str = "stand-in"
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()
    delay: float = 0.0
    then: Reply | None = None

    @classmethod
    def text(cls, content: str, model: str = "stand-in") -> Reply:
        return cls("text", content, model)

    @classmethod
    def reasoning_only(cls) -> Reply:
        """An empty answer beside reasoning, as a thinking model may give."""
        return cls("reasoning")

    @classmethod
    def status_only(cls, status: int, retry_after: int | None = None) -> Reply:
        headers = () if retry_after is None else (("Retry-After", str(retry_after)),)
        return cls("status", status=status, headers=headers)

    @classmethod
    def malformed(cls) -> Reply:
        return cls("malformed")

    @classmethod
    def oversized(cls, size: int) -> Reply:
        return cls("text", "x" * size)

    @classmethod
    def truncated(cls, content: str) -> Reply:
        """An answer the model stopped at its output limit."""
        return cls("truncated", content)

    @classmethod
    def slow(cls, seconds: float, then: Reply) -> Reply:
        return cls("slow", delay=seconds, then=then)

    @classmethod
    def redirect(cls, location: str) -> Reply:
        return cls("status", status=307, headers=(("Location", location),))


def _answer(api: Api, reply: Reply) -> tuple[int, list[tuple[str, str]], bytes]:
    if reply.kind == "status":
        return reply.status, list(reply.headers), b"{}"
    if reply.kind == "malformed":
        return 200, [("Content-Type", "application/json")], b"<html>not json"
    content = "" if reply.kind == "reasoning" else reply.content
    stop = "length" if reply.kind == "truncated" else "stop"
    body: dict[str, Any]
    if api == "ollama":
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if reply.kind == "reasoning":
            message["thinking"] = "Let me think about this."
        body = {"model": reply.model, "message": message, "done": True, "done_reason": stop}
    else:
        message = {"role": "assistant", "content": content}
        if reply.kind == "reasoning":
            message["reasoning_content"] = "Let me think about this."
        body = {"choices": [{"message": message, "finish_reason": stop}], "model": reply.model}
    return reply.status, [("Content-Type", "application/json")], json.dumps(body).encode()


@dataclass
class ModelServer:
    api: Api
    url: str
    routes: Routes
    default: Reply = field(default_factory=lambda: Reply.text("stand-in reply"))
    healthy: bool = True
    max_in_flight: int = 0
    _queue: deque[Reply] = field(default_factory=deque)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _in_flight: int = 0

    def script(self, *replies: Reply) -> None:
        with self._lock:
            self._queue.extend(replies)

    @property
    def seen(self) -> list[SeenRequest]:
        return list(self.routes.seen)

    @property
    def chats(self) -> list[SeenRequest]:
        """The chat requests received, each with the body as sent."""
        path = CHAT_PATHS[self.api]
        return [seen for seen in self.routes.seen if seen.path == path]

    def chat_bodies(self) -> list[dict[str, Any]]:
        return [json.loads(seen.body) for seen in self.chats]

    def _chat(self, path: str) -> Generated:
        with self._lock:
            reply = self._queue.popleft() if self._queue else self.default
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            while reply.kind == "slow":
                if self.routes.stopping.wait(reply.delay):
                    return 503, [], 2, [b"{}"]
                assert reply.then is not None
                reply = reply.then
        finally:
            with self._lock:
                self._in_flight -= 1
        status, headers, body = _answer(self.api, reply)
        return status, headers, len(body), [body]

    def _health(self, path: str) -> Generated:
        if not self.healthy:
            return 503, [], 2, [b"{}"]
        body = json.dumps({"version": "0.34.0"} if self.api == "ollama" else {"data": [{"id": "stand-in"}]}).encode()
        return 200, [("Content-Type", "application/json")], len(body), [body]


@contextmanager
def model_server(api: Api, tls: TlsMaterial | None = None) -> Iterator[ModelServer]:
    """Serve a stand-in model over HTTP, or HTTPS with ``tls``; ``url`` is the endpoint an instance names."""
    with fixture_server(tls) as fixture:
        scheme = "https" if tls is not None else "http"
        base = f"{scheme}://127.0.0.1:{fixture.port}"
        server = ModelServer(api, base if api == "ollama" else f"{base}/v1", fixture.routes)
        fixture.routes.generated[CHAT_PATHS[api]] = server._chat
        fixture.routes.generated[HEALTH_PATHS[api]] = server._health
        yield server
