"""An OpenAI-compatible chat API: ``POST {endpoint}/chat/completions``, health ``GET {endpoint}/models``.

The operator's endpoint URL includes any version prefix (``/v1``). Requests are
not streamed; images travel as ``image_url`` content parts holding ``data:``
URLs. The configured material settings are sent as ``temperature``, ``top_p``,
``seed`` and ``max_tokens``. The answer is ``choices[0].message.content``;
``reasoning_content`` and every other field are ignored, and
``finish_reason: length`` marks an answer cut at the output limit.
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

IMPLEMENTATION_ID = "openai-compatible"
_SETTINGS = {"temperature": "temperature", "top_p": "top_p", "seed": "seed", "max_output_tokens": "max_tokens"}


def build(model: str, message: Message, material: Mapping[str, Any]) -> dict[str, Any]:
    content: str | list[dict[str, Any]] = message.text
    if message.images:
        content = [{"type": "text", "text": message.text}] + [
            {
                "type": "image_url",
                "image_url": {"url": f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"},
            }
            for image in message.images
        ]
    body: dict[str, Any] = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": message.system}, {"role": "user", "content": content}],
    }
    body.update({_SETTINGS[name]: value for name, value in material.items()})
    return body


def read(reply: Mapping[str, Any]) -> Answer:
    choices = reply.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ModelFailure("extraction_failed", "the model's reply has no choices")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ModelFailure("extraction_failed", "the model's reply has no message")
    return Answer(
        answer_text(message.get("content")),
        reported_model(reply.get("model")),
        truncated=choice.get("finish_reason") == "length",
    )


DIALECT = Dialect(
    implementation_id=IMPLEMENTATION_ID,
    chat_path="/chat/completions",
    health_path="/models",
    manifest=Path(__file__).with_name("openai-compatible.manifest.json"),
    build=build,
    read=read,
)


def implementation() -> Implementation:
    return chat_implementation(DIALECT)
