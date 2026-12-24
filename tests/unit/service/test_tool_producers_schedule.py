"""The tool-level producers in one concurrent schedule over one artifact store (T-439).

``web_open``, ``document_render``, ``document_media`` and ``image_transform`` publish into the same store while
artifacts are released, calls are canceled part way and artifacts expire. After every round the store's byte
budget, each application's share and the files on disk agree with the records it holds, and once everything
has expired nothing is left.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections import Counter
from typing import Any

import image_fixtures as fx
import pytest
from artifact_support import APP_A, LIFETIME_SECONDS
from document_support import Detector, call, core, provider_data, upload
from image_support import detect, image_original
from in_process_worker import in_process
from pdf_support import PdfWorker, checking
from test_artifact_lifecycle import assert_consistent, files_of
from test_web_open_handler import PLAIN, rig

from grenslan.config.provider_config import validate_provider_config
from grenslan.extraction import families
from grenslan.extraction.replies import Detected
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_registry
from grenslan.providers.runtime import ProviderSet
from grenslan.service import recheck
from grenslan.service.document_tools import DocumentMediaHandler, DocumentRenderHandler
from grenslan.service.image_tools import ImageTransformHandler
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

pytestmark = pytest.mark.gate("I-G02")

EMBEDDED = ((1, "PNG", 8), (2, "JPEG", 8), (3, "PNG", 8))


def _artifact_ids(outcome: Any) -> list[str]:
    """The IDs of the artifacts an outcome lists, wherever its tool puts them."""
    result = getattr(outcome, "result", None) or {}
    found: list[str] = []
    for item in result.get("items", ()):
        found += [artifact["artifact_id"] for artifact in (item.get("retrieval") or {}).get("artifacts", ())]
    found += [artifact["artifact_id"] for artifact in result.get("artifacts", ())]
    found += [entry["artifact"]["artifact_id"] for entry in result.get("media", ()) if "artifact" in entry]
    if "artifact" in result:
        found.append(result["artifact"]["artifact_id"])
    return found


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_tool_producers_in_one_schedule_keep_the_store_consistent(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    pdf = PdfWorker(4, embedded=EMBEDDED)

    async def extraction(media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
        if media_type == "application/pdf":
            return await pdf(media_type, format, body, **kwargs)
        return await in_process(media_type, format, body, **kwargs)

    async def confined(*args: object) -> None:
        return None

    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", extraction)
    monkeypatch.setattr(recheck, "run_extraction", checking)
    chooser = random.Random(seed)  # noqa: S311 - a reproducible schedule, not a secret
    async with rig(tmp_path) as r:
        h = r.artifacts
        data = provider_data(pdf=True)
        data["providers"]["pdf"]["limits"] = {"max_pixels": 1_000_000}
        data["providers"]["image"] = {"family": "content", "implementation": "image", "enabled": True, "limits": {}}
        data["routing"]["content"].append("image")
        registry = builtin_registry()
        providing = await ProviderSet.start(
            validate_provider_config(data, registry.specs()), registry, resolver=system_resolver
        )
        try:
            derivations = Derivations(h.store, providing)
            inspection = core(h, providing, derivations)
            pdf_uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected("pdf")))
            render = DocumentRenderHandler(inspection, derivations, pdf_uploads)
            media = DocumentMediaHandler(inspection, derivations, pdf_uploads)
            transform = ImageTransformHandler(
                inspection, derivations, Uploads(h.store, UploadSettings(), detect=detect)
            )
            report = await upload(h, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
            picture = await image_original(h, fx.png("RGB", (64, 32)), "image/png")
            owned: list[tuple[Any, str]] = []
            published: Counter[str] = Counter()
            canceled = released = 0

            async def produce() -> tuple[Any, Any]:
                kind = chooser.choice(("web_open", "render", "media", "transform"))
                context, outcome = await _run(kind)
                published[kind] += len(_artifact_ids(outcome))
                return context, outcome

            async def _run(kind: str) -> tuple[Any, Any]:
                if kind == "web_open":
                    url = f"https://example.org/{chooser.randint(0, 5)}"
                    return PLAIN, await r.open(PLAIN, url=url, route="http", freshness="fresh_independent")
                if kind == "render":
                    page = chooser.randint(1, 4)
                    dpi = chooser.choice((36, 72, 96))
                    return APP_A, await call(
                        render, "document_render", artifact_uri=report, selection={"pages": [page]}, dpi=dpi
                    )
                if kind == "media":
                    return APP_A, await call(media, "document_media", artifact_uri=report)
                width = chooser.randint(4, 32)
                region = {"coordinate_space": "pixels", "x": 0, "y": 0, "width": width, "height": 8}
                return APP_A, await call(
                    transform, "image_transform", artifact_uri=picture, operation="crop", region=region
                )

            async def step() -> None:
                nonlocal canceled, released
                roll = chooser.random()
                if roll < 0.15 and owned:
                    context, artifact_id = owned.pop(chooser.randrange(len(owned)))
                    with contextlib.suppress(Exception):
                        h.store.release(context, artifact_id)
                    released += 1
                    return
                task = asyncio.ensure_future(produce())
                if roll < 0.3:
                    await asyncio.sleep(chooser.uniform(0, 0.002))
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                    canceled += 1
                    return
                context, outcome = await task
                owned.extend((context, artifact_id) for artifact_id in _artifact_ids(outcome))

            for _ in range(15):
                await asyncio.gather(*(step() for _ in range(chooser.randint(1, 6))))
                await asyncio.sleep(0)
                assert_consistent(h)
                if chooser.random() < 0.2:
                    h.clock.advance(chooser.uniform(0, LIFETIME_SECONDS / 3))
                    h.store.expire()
                    assert_consistent(h)
            assert set(published) == {"web_open", "render", "media", "transform"}, published
            assert all(published.values()), published
            assert released > 0
            assert canceled > 0
            h.clock.advance(LIFETIME_SECONDS * 2)
            h.store.expire()
            assert_consistent(h)
            assert h.budget.used == 0
            assert files_of(h) == set()
            assert h.store._application_bytes == {}
        finally:
            await providing.shutdown()
