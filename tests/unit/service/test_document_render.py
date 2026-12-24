"""``document_render`` over PDF: bounded images of pages and regions, checked before they are published (TC-030)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import APP_A, OTHER_USER, Harness, make_harness
from document_support import Detector, call, core, provider_data, upload
from pdf_support import PdfWorker, checking
from PIL import Image

from grenslan.config.provider_config import validate_provider_config
from grenslan.contracts.envelope import Issue
from grenslan.extraction import families
from grenslan.extraction.replies import Detected
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service import recheck
from grenslan.service.document_tools import DocumentRenderHandler
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def setup(
    h: Harness, monkeypatch: pytest.MonkeyPatch, worker: PdfWorker, **limits: int
) -> tuple[DocumentRenderHandler, str]:
    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    monkeypatch.setattr(recheck, "run_extraction", checking)
    data = provider_data(pdf=True)
    data["providers"]["pdf"]["limits"] = limits
    registry = builtin_registry()
    config = validate_provider_config(data, registry.specs())
    providing = await ProviderSet.start(config, registry, resolver=system_resolver)
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf")))
    handler = DocumentRenderHandler(core(h, providing, derivations), derivations, uploads)
    uri = await upload(h, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
    return handler, uri


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


def material(item: dict[str, Any]) -> dict[str, Any]:
    return {entry["name"]: entry["value"] for entry in item["processing"]["material_configuration"]}


async def render(handler: DocumentRenderHandler, uri: str, **arguments: Any) -> Any:
    return await call(handler, "document_render", artifact_uri=uri, **arguments)


@pytest.mark.gate("D-G05")
async def test_render_lowers_dpi_to_fit_the_pixel_bound(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    outcome = await render(handler, uri, selection={"pages": [1]}, dpi=900)
    assert codes(outcome) == ["resource_limit"]
    assert "dpi was lowered to 300" in outcome.issues[0].message
    (call_fields,) = [entry["fields"] for entry in worker.calls if entry.get("operation") == "render"]
    assert call_fields["dpi"] == 300
    assert call_fields["max_pixels"] > 0


@pytest.mark.gate("D-G03")
@pytest.mark.gate("D-G07")
async def test_a_region_renders_only_that_region(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    region = {"coordinate_space": "points", "x": 72, "y": 72, "width": 100, "height": 50}
    outcome = await render(handler, uri, selection={"pages": [2], "region": region}, dpi=72)
    assert outcome.status.value == "completed"
    (item,) = outcome.result["content"]
    assert material(item)["width"] == 100
    assert material(item)["height"] == 50
    assert item["locator"]["region"] == {
        "coordinate_space": "points",
        "x": 72.0,
        "y": 72.0,
        "width": 100.0,
        "height": 50.0,
    }
    normalized = {"coordinate_space": "normalized", "x": 0.5, "y": 0.5, "width": 0.5, "height": 0.25}
    await render(handler, uri, selection={"pages": [1], "region": normalized}, dpi=72)
    pixels = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": 300, "height": 150}
    await render(handler, uri, selection={"pages": [1], "region": pixels}, dpi=150)
    asked = [entry["fields"]["region"] for entry in worker.calls if entry.get("operation") == "render"]
    assert asked[1] == [306.0, 396.0, 306.0, 198.0]
    assert asked[2] == [0.0, 0.0, 144.0, 72.0]


@pytest.mark.gate("D-G03")
async def test_a_render_names_its_parent_page_region_and_dpi(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3))
    outcome = await render(handler, uri, selection={"pages": [1, 3]}, dpi=72, format="jpeg")
    assert outcome.status.value == "completed"
    artifacts = outcome.result["artifacts"]
    assert [artifact["representation"] for artifact in artifacts] == ["image", "image"]
    assert [artifact["media_type"] for artifact in artifacts] == ["image/jpeg", "image/jpeg"]
    original = uri.rsplit("/", 1)[1]
    assert all(artifact["parent_artifact_ids"] == [original] for artifact in artifacts)
    first = material(outcome.result["content"][0])
    assert (first["page"], first["dpi"], first["format"], first["region_width"]) == (1, 72, "jpeg", 612.0)
    assert outcome.result["content"][1]["locator"]["page"] == 3
    assert artifacts[0]["processing"]["method"] == "render"
    assert outcome.result["coverage"]["complete"] is True


async def test_render_needs_pages(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3))
    assert codes(await render(handler, uri, selection={"section": "1"})) == ["invalid_request"]
    beyond = await render(handler, uri, selection={"pages": [4]})
    assert codes(beyond) == ["invalid_request"]
    assert "3 pages" in beyond.issues[0].message


async def test_another_contexts_render_is_not_found(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3))
    outcome = await render(handler, uri, selection={"pages": [1]})
    image = outcome.result["artifacts"][0]["uri"]
    assert codes(await call(handler, "document_render", OTHER_USER, artifact_uri=uri, selection={"pages": [1]})) == [
        "not_found"
    ]
    assert codes(await call(handler, "document_render", OTHER_USER, artifact_uri=image, selection={"pages": [1]})) == [
        "not_found"
    ]


@pytest.mark.gate("D-G08")
async def test_a_mislabeled_render_is_dropped(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3, mislabel=True))
    outcome = await render(handler, uri, selection={"pages": [1]}, dpi=72)
    assert outcome.status.value == "failed"
    assert codes(outcome) == ["extraction_failed"]
    assert "not the image/png" in outcome.issues[0].message


async def test_webp_and_jpeg_are_offered(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    outcome = await render(handler, uri, selection={"pages": [1]}, dpi=10, format="jpeg", delivery="inline")
    (item,) = outcome.result["content"]
    assert item["media_type"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(item["inline_base64"]))) as picture:
        assert picture.format == "JPEG"
    await render(handler, uri, selection={"pages": [1]}, format="webp")
    assert [entry["fields"]["image_format"] for entry in worker.calls if entry.get("operation") == "render"] == [
        "jpeg",
        "webp",
    ]


async def test_pages_past_the_item_limit_are_omitted(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(5), max_items=2)
    outcome = await render(handler, uri, selection={"pages": [1, 2, 3, 4]}, dpi=10)
    assert outcome.status.value == "partial"
    assert [item["locator"]["page"] for item in outcome.result["content"]] == [1, 2]
    assert outcome.result["coverage"]["omitted"] == [{"type": "page", "page": 3}, {"type": "page", "page": 4}]


async def test_a_region_off_the_page_is_an_invalid_request(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3))
    region = {"coordinate_space": "points", "x": 700.0, "y": 10.0, "width": 50.0, "height": 50.0}
    outcome = await render(handler, uri, selection={"pages": [1], "region": region})
    assert codes(outcome) == ["invalid_request"]


@pytest.mark.gate("D-G07")
async def test_a_render_is_a_reference_unless_inline_is_asked(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text-oriented client gets a reference and no image bytes; an image-capable one asks for them inline."""
    handler, uri = await setup(harness, monkeypatch, PdfWorker(3))
    by_default = await render(handler, uri, selection={"pages": [1]}, dpi=10)
    (item,) = by_default.result["content"]
    assert "inline_base64" not in item
    assert item["artifact"]["uri"].startswith("grenslan://")
    inline = await render(handler, uri, selection={"pages": [1]}, dpi=10, delivery="inline")
    (shown,) = inline.result["content"]
    assert base64.b64decode(shown["inline_base64"]).startswith(b"\x89PNG")


def handler_reuse(handler: DocumentRenderHandler) -> Any:
    return handler._derivations.reuse


def renders(worker: PdfWorker) -> int:
    return sum(1 for entry in worker.calls if entry.get("operation") == "render")


def ids(outcome: Any) -> list[str]:
    return [str(artifact["artifact_id"]) for artifact in outcome.result["artifacts"]]


@pytest.mark.gate("A-G03")
async def test_the_same_render_is_reused_without_the_provider(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    first = await render(handler, uri, selection={"pages": [1, 2]}, dpi=72)
    second = await render(handler, uri, selection={"pages": [2, 1]}, dpi=72)
    assert renders(worker) == 1
    assert ids(second) == ids(first)
    assert second.result["content"] == first.result["content"]
    inline = await render(handler, uri, selection={"pages": [1, 2]}, dpi=72, delivery="inline")
    assert renders(worker) == 1
    assert base64.b64decode(inline.result["content"][0]["inline_base64"]).startswith(b"\x89PNG")


@pytest.mark.gate("A-G03")
@pytest.mark.parametrize(
    "changed",
    [
        {"selection": {"pages": [2]}},
        {
            "selection": {
                "pages": [1],
                "region": {"coordinate_space": "points", "x": 0, "y": 0, "width": 50, "height": 50},
            }
        },
        {"dpi": 100},
        {"format": "jpeg"},
        {"max_width": 40},
    ],
)
async def test_a_render_differing_in_page_region_dpi_or_format_derives_again(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any]
) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    first = await render(handler, uri, selection={"pages": [1]}, dpi=72)
    second = await render(handler, uri, **{"selection": {"pages": [1]}, "dpi": 72, **changed})
    assert renders(worker) == 2
    assert set(ids(first)).isdisjoint(ids(second))
    if "max_width" not in changed:
        # The stand-in worker does not lower the dpi for a size bound, so only the other inputs show in the record.
        assert material(second.result["content"][0]) != material(first.result["content"][0])


@pytest.mark.gate("A-G02")
@pytest.mark.gate("A-G03")
async def test_a_released_render_is_rendered_again(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    first = await render(handler, uri, selection={"pages": [1, 2]}, dpi=72)
    harness.store.release(APP_A, ids(first)[1])
    second = await render(handler, uri, selection={"pages": [1, 2]}, dpi=72)
    assert renders(worker) == 2
    assert ids(first)[1] not in ids(second)
    async with harness.store.deliver(APP_A, ids(second)[1]) as delivery:
        assert (await delivery.read_all()).startswith(b"\x89PNG")


@pytest.mark.gate("A-G03")
async def test_concurrent_identical_renders_render_once(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    one, two = await asyncio.gather(
        render(handler, uri, selection={"pages": [1]}, dpi=72), render(handler, uri, selection={"pages": [1]}, dpi=72)
    )
    assert renders(worker) == 1
    assert ids(one) == ids(two)
    assert handler_reuse(handler)._locks == {}


@pytest.mark.gate("A-G03")
async def test_another_owner_renders_its_own(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(3)
    handler, uri = await setup(harness, monkeypatch, worker)
    mine = await render(handler, uri, selection={"pages": [1]}, dpi=72)
    theirs_uri = await upload(
        harness, b"%PDF-1.7 stand-in", label="report.pdf", context=OTHER_USER, media_type="application/pdf"
    )
    theirs = await call(
        handler, "document_render", OTHER_USER, artifact_uri=theirs_uri, selection={"pages": [1]}, dpi=72
    )
    assert renders(worker) == 2
    assert set(ids(mine)).isdisjoint(ids(theirs))


@pytest.mark.gate("A-G03")
async def test_a_kept_render_whose_bytes_changed_is_an_integrity_error(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = PdfWorker(1)
    handler, uri = await setup(harness, monkeypatch, worker)
    first = await render(handler, uri, selection={"pages": [1]}, dpi=72)
    (kept,) = ids(first)
    path = harness.store._live[kept].blob.path
    path.chmod(0o600)
    path.write_bytes(path.read_bytes() + b"tampered")
    outcome = await render(handler, uri, selection={"pages": [1]}, dpi=72, delivery="inline")
    assert outcome.status.value == "failed"
    assert outcome.issues[0].code == "integrity_error"


@pytest.mark.gate("A-G03")
async def test_a_render_made_by_another_instance_is_not_kept(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = PdfWorker(1)
    handler, uri = await setup(harness, monkeypatch, worker)
    derivations = handler._derivations
    made = derivations.images

    async def images(*args: Any, **kwargs: Any) -> Any:
        value = await made(*args, **kwargs)
        return value if isinstance(value, Issue) else dataclasses.replace(value, provider_id="another-instance")

    monkeypatch.setattr(derivations, "images", images)
    await render(handler, uri, selection={"pages": [1]}, dpi=72)
    await render(handler, uri, selection={"pages": [1]}, dpi=72)
    assert renders(worker) == 2
    assert len(handler_reuse(handler)) == 0


@pytest.mark.gate("I-G02")
async def test_two_instances_of_one_format_never_reuse_each_others_renders(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With two PDF instances, a render is reused only when the instance that made it serves again (T-438)."""

    async def confined(*args: object) -> None:
        return None

    worker = PdfWorker(1)
    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    monkeypatch.setattr(recheck, "run_extraction", checking)
    data = provider_data(pdf=True)
    data["providers"]["pdf_b"] = dict(data["providers"]["pdf"])
    data["routing"]["content"].append("pdf_b")
    registry = builtin_registry()
    providing = await ProviderSet.start(
        validate_provider_config(data, registry.specs()), registry, resolver=system_resolver
    )
    derivations = Derivations(harness.store, providing)
    uploads = Uploads(harness.store, UploadSettings(), detect=Detector(Detected("pdf")))
    handler = DocumentRenderHandler(core(harness, providing, derivations), derivations, uploads)
    uri = await upload(harness, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
    serving = {provider_id: providing._instances[provider_id].health for provider_id in ("pdf", "pdf_b")}

    def only(provider_id: str) -> None:
        for other, health in serving.items():
            if other == provider_id:
                providing._instances[other].health = dataclasses.replace(health, state="ready")
            else:
                providing._instances[other].health = dataclasses.replace(health, state="unavailable")

    try:
        first = await render(handler, uri, selection={"pages": [1]}, dpi=72)
        only("pdf_b")
        second = await render(handler, uri, selection={"pages": [1]}, dpi=72)
        only("pdf")
        third = await render(handler, uri, selection={"pages": [1]}, dpi=72)
    finally:
        await providing.shutdown()
    assert renders(worker) == 2
    assert ids(second) != ids(first)
    assert ids(third) == ids(first)
    assert [outcome.result["artifacts"][0]["processing"]["provider"] for outcome in (first, second)] == ["pdf", "pdf_b"]
