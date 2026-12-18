"""Images inspected, transformed and recognized through the content and OCR processors, on whichever artifact the
caller names, original or derived (D-G03, PC-046, PC-047)."""

from __future__ import annotations

import asyncio
import io
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import image_fixtures as fx
import pytest
from artifact_support import APP_A, Harness, make_harness
from document_support import invocation_for, provider_data, started, upload
from in_process_worker import in_process
from PIL import Image, ImageDraw, ImageFont

from grenslan.contracts.envelope import Issue
from grenslan.extraction import families, ocr_provider
from grenslan.extraction.svg import STYLESHEETS_NOT_APPLIED
from grenslan.providers import contract as pc
from grenslan.service.representations import Derivations, DerivedImage

FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
PROCESSING = {
    "method": "render",
    "kind": "deterministic",
    "provider": "pdf",
    "performed_at": "2027-01-15T08:00:00Z",
    "material_configuration": [{"name": "implementation_version", "value": "1"}],
}
STYLED_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><style>rect{fill:red}</style>'
    b'<rect width="40" height="20"/></svg>'
)


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def derivations(h: Harness, monkeypatch: pytest.MonkeyPatch, *, tesseract: bool = False) -> Derivations:
    monkeypatch.setattr(families, "run_extraction", in_process)
    monkeypatch.setattr(ocr_provider, "run_extraction", in_process)
    data = provider_data(pdf=False, max_memory_bytes=1 << 30)
    data["providers"]["image"] = {"family": "content", "implementation": "image", "enabled": True, "limits": {}}
    data["routing"]["content"] = [*data["routing"]["content"], "image"]
    if tesseract:
        data["providers"]["reader"] = {
            "family": "ocr",
            "implementation": "tesseract",
            "enabled": True,
            "limits": {},
            "ocr": {"model_assisted": False, "languages": ["eng"]},
        }
        data["routing"]["ocr"] = ["reader"]
    return Derivations(h.store, await started(data))


def id_of(uri: str) -> str:
    return uri.rsplit("/", 1)[1]


def size_of(data: bytes) -> tuple[int, int]:
    return Image.open(io.BytesIO(data)).size


async def test_transform_of_a_derived_render_reads_the_render(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await derivations(harness, monkeypatch)
    original = id_of(await upload(harness, fx.png("RGB", (100, 50)), media_type="image/png"))
    published = await harness.store.publish_derived(
        invocation_for(APP_A, "document_render"),
        original,
        fx.png("RGB", (40, 20)),
        representation="image",
        media_type="image/png",
        processing=PROCESSING,
    )
    assert published.artifact is not None
    derived = published.artifact["artifact_id"]
    found = await made.transformed(
        invocation_for(APP_A, "image_transform"),
        derived,
        "png",
        lambda resource: pc.TransformRequest(resource, "convert", format="webp"),
        timeout=30,
    )
    assert not isinstance(found, Issue), found
    image, issues, provider_id = found
    assert isinstance(image, DerivedImage)
    assert (image.media_type, size_of(image.data), issues, provider_id) == ("image/webp", (40, 20), (), "image")
    assert image.processing["method"] == "pillow-transform"


async def test_inspected_returns_provider_issues(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    made = await derivations(harness, monkeypatch)
    svg = id_of(await upload(harness, STYLED_SVG, media_type="image/svg+xml"))
    found = await made.inspected(invocation_for(APP_A, "image_inspect"), svg, "svg", timeout=30)
    assert not isinstance(found, Issue), found
    inspection, issues = found
    assert inspection.detected_format == "svg"
    assert [(issue.code, issue.message, issue.provider) for issue in issues] == [
        ("unsupported_capability", STYLESHEETS_NOT_APPLIED, "image")
    ]


async def test_transform_refusal_is_the_providers_issue(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    made = await derivations(harness, monkeypatch)
    original = id_of(await upload(harness, fx.png("RGB"), media_type="image/png"))
    found = await made.transformed(
        invocation_for(APP_A, "image_transform"),
        original,
        "png",
        lambda resource: pc.TransformRequest(resource, "convert", format="png", frame=3),
        timeout=30,
    )
    assert isinstance(found, Issue)
    assert (found.code, found.provider) == ("invalid_request", "image")


async def test_recognized_frames_names_the_provider(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("tesserocr")
    if not FONT.exists():
        pytest.skip("the DejaVu Sans font is not installed")
    made = await derivations(harness, monkeypatch, tesseract=True)
    picture = Image.new("RGB", (800, 200), "white")
    ImageDraw.Draw(picture).text((40, 70), "Invoice 2048", fill="black", font=ImageFont.truetype(str(FONT), 48))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    original = id_of(await upload(harness, out.getvalue(), media_type="image/png"))
    found = await made.recognized_frames(
        invocation_for(APP_A, "image_ocr"), original, "png", [1], region=None, languages=(), provider=None, timeout=60
    )
    assert not isinstance(found, Issue), found
    result, issues, provider_id = found
    assert provider_id == "reader"
    assert issues == ()
    assert "2048" in " ".join(block.text for block in result.blocks)


@pytest.mark.parametrize(("named", "code"), [("nobody", "unsupported_capability")])
async def test_recognized_frames_refuses_an_unknown_provider(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, named: str, code: str
) -> None:
    made = await derivations(harness, monkeypatch)
    original = id_of(await upload(harness, fx.png("RGB"), media_type="image/png"))
    found: Any = await made.recognized_frames(
        invocation_for(APP_A, "image_ocr"), original, "png", [1], region=None, languages=(), provider=named, timeout=5
    )
    assert isinstance(found, Issue)
    assert found.code == code


@pytest.mark.gate("A-G02")
async def test_a_transform_canceled_while_its_processor_runs_leaves_no_staging_or_bytes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    made = await derivations(harness, monkeypatch)
    original = id_of(await upload(harness, fx.png("RGB", (100, 50)), media_type="image/png"))
    used = harness.budget.used
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    called = asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        called.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(families, "run_extraction", held)
    task = asyncio.create_task(
        made.transformed(
            invocation_for(APP_A, "image_transform"),
            original,
            "png",
            lambda resource: pc.TransformRequest(resource, "convert", format="webp"),
            timeout=60,
        )
    )
    await asyncio.wait_for(called.wait(), 10)
    assert any(path.name.startswith("grenslan-staging") for path in temporary.iterdir())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [path for path in temporary.iterdir() if path.name.startswith("grenslan-staging")] == []
    assert harness.budget.used == used
    assert list(harness.store._live) == [original]
