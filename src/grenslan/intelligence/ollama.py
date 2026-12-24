"""Ollama's native chat API: ``POST {endpoint}/api/chat``, health ``GET {endpoint}/api/version``.

Requests are not streamed and ask the model not to think aloud (``think: false``);
images travel base64-encoded in the user message's ``images``. The configured
material settings map to ``options`` (``max_output_tokens`` as ``num_predict``).
The answer is ``message.content``; ``message.thinking`` and every other field
are ignored, and ``done_reason: length`` marks an answer cut at the output limit.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grenslan.intelligence.chat import Answer, Dialect, Message, answer_text, reported_model
from grenslan.intelligence.chat import implementation as chat_implementation
from grenslan.intelligence.transport import ModelFailure
from grenslan.providers.registry import Implementation

IMPLEMENTATION_ID = "ollama"
_OPTIONS = {"temperature": "temperature", "top_p": "top_p", "seed": "seed", "max_output_tokens": "num_predict"}


def build(model: str, message: Message, material: Mapping[str, Any]) -> dict[str, Any]:
    user: dict[str, Any] = {"role": "user", "content": message.text}
    if message.images:
        user["images"] = [base64.b64encode(image.data).decode("ascii") for image in message.images]
    body: dict[str, Any] = {
        "model": model,
        "stream": False,
        "think": False,
        "messages": [{"role": "system", "content": message.system}, user],
    }
    options = {_OPTIONS[name]: value for name, value in material.items()}
    if options:
        body["options"] = options
    return body


def read(reply: Mapping[str, Any]) -> Answer:
    message = reply.get("message")
    if not isinstance(message, dict):
        raise ModelFailure("extraction_failed", "the model's reply has no message")
    return Answer(
        answer_text(message.get("content")),
        reported_model(reply.get("model")),
        truncated=reply.get("done_reason") == "length",
    )


DIALECT = Dialect(
    implementation_id=IMPLEMENTATION_ID,
    chat_path="/api/chat",
    health_path="/api/version",
    manifest=Path(__file__).with_name("ollama.manifest.json"),
    build=build,
    read=read,
)


def implementation() -> Implementation:
    return chat_implementation(DIALECT)
