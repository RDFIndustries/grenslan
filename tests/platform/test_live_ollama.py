"""The Ollama adapter against a real Ollama endpoint: each capability once.

Skipped unless ``--run-live-inference`` is given. The endpoint is ``GRENSLAN_LIVE_OLLAMA`` (default
``http://127.0.0.1:11434``), the model ``GRENSLAN_LIVE_OLLAMA_MODEL`` (default ``qwen3.5:9b``). A model's answer
is not checked for quality, only that it is an answer attributed as generated, and for model-assisted OCR that it
reads the large printed word in the test image.

This is opt-in platform evidence recorded beside the gates in ``ARTIFACTS-VALIDATION.md``; gate A-G06 runs each
capability through the stand-in model server instead (PRP-005 §7), so these tests carry no gate.
"""

from __future__ import annotations

import io
import os
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont

from grenslan.intelligence import ollama
from grenslan.providers import contract as pc

from intelligence_fixtures import LIMITS, MemoryResources, execution, instance, lifecycle

pytestmark = pytest.mark.live_inference

ENDPOINT = os.environ.get("GRENSLAN_LIVE_OLLAMA", "http://127.0.0.1:11434")
MODEL = os.environ.get("GRENSLAN_LIVE_OLLAMA_MODEL", "qwen3.5:9b")
SECONDS = 300.0
TEXT = (
    "The river rose two meters overnight after three days of rain. The old stone bridge held, and the town "
    "council closed the riverside road as a precaution. No one was hurt."
)


def word_image(word: str) -> bytes:
    image = Image.new("RGB", (640, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 40), word, fill="black", font=ImageFont.load_default(size=96))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


async def ask(capability: str, data: bytes, media_type: str, **kw: Any) -> pc.Passage:
    settings = instance(
        SimpleNamespace(url=ENDPOINT),  # type: ignore[arg-type]
        "ollama",
        material={"temperature": 0.0, "seed": 7},
        limits={**LIMITS, "timeout_ms": int(SECONDS * 1000), "max_output_bytes": 1_000_000},
    )
    settings.settings["intelligence"]["model"] = MODEL
    provider: Any = ollama.implementation().factory(settings)
    started = await provider.initialize(lifecycle())
    assert started.outcome == "completed", started.issues
    try:
        resources = MemoryResources()
        resource = resources.add(data, media_type)
        request = pc.IntelligenceRequest(capability, (resource,), **kw)  # type: ignore[arg-type]
        result = await provider.interpret(request, execution(resources, seconds=SECONDS))
    finally:
        await provider.shutdown(lifecycle())
    assert result.outcome in ("completed", "partial"), result.issues
    assert result.value is not None
    passage: pc.Passage = result.value.passages[0]
    assert len(result.value.passages) == 1
    assert str(passage.text).strip()
    return passage


@pytest.mark.parametrize("capability", ["summarization", "document_interpretation"])
async def test_text_is_read(capability: str) -> None:
    passage = await ask(capability, TEXT.encode(), "text/plain; charset=utf-8")
    assert passage.processing.kind == "generated"
    assert passage.processing.method == capability


async def test_text_is_translated() -> None:
    passage = await ask("translation", TEXT.encode(), "text/plain; charset=utf-8", target_language="de")
    assert passage.processing.target_language == "de"


async def test_an_image_is_described() -> None:
    passage = await ask("vision", word_image("HELLO"), "image/png")
    assert passage.processing.kind == "generated"


async def test_printed_text_is_recognized() -> None:
    passage = await ask("model_ocr", word_image("HARBOR"), "image/png")
    assert passage.processing.kind == "ocr"
    assert passage.processing.model_assisted
    assert passage.uncertain
    assert "HARBOR" in str(passage.text).upper()
