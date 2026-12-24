"""The stand-in model server speaks both chat APIs the intelligence adapters use."""

from __future__ import annotations

import json
import urllib.request

import pytest

from model_fixtures import Reply, model_server

pytestmark = pytest.mark.gate("A-G06")


def post(url: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")  # noqa: S310 - loopback stand-in
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - loopback stand-in
        return response.status, json.loads(response.read())


def test_ollama_reply_and_recorded_request() -> None:
    with model_server("ollama") as server:
        server.script(Reply.text("hola"))
        status, body = post(f"{server.url}/api/chat", {"model": "m", "messages": []})
        assert status == 200
        assert body == {"model": "stand-in", "message": {"role": "assistant", "content": "hola"}, "done": True,
                        "done_reason": "stop"}  # fmt: skip
        assert [json.loads(seen.body) for seen in server.chats] == [{"model": "m", "messages": []}]


def test_openai_reply_and_recorded_request() -> None:
    with model_server("openai") as server:
        server.script(Reply.text("hola"))
        status, body = post(f"{server.url}/chat/completions", {"model": "m", "messages": []})
        assert status == 200
        assert body == {
            "choices": [{"message": {"role": "assistant", "content": "hola"}, "finish_reason": "stop"}],
            "model": "stand-in",
        }
        assert len(server.chats) == 1


def test_scripted_replies_are_used_in_order_then_the_default() -> None:
    with model_server("ollama") as server:
        server.script(Reply.text("one"), Reply.truncated("two"))
        answers = [post(f"{server.url}/api/chat", {})[1] for _ in range(3)]
        assert [answer["message"]["content"] for answer in answers] == ["one", "two", "stand-in reply"]  # type: ignore[index]
        assert answers[1]["done_reason"] == "length"
