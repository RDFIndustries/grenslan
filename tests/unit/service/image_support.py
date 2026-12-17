"""Shared fixtures for the ``image_*`` tools: the image processor, an optional OCR instance, detection and the
parser worker run in this process, and images published as originals or as images derived from them."""

from __future__ import annotations

from typing import Any

import pytest
from artifact_support import APP_A, Harness
from document_support import core, invocation_for, provider_data, started, upload
from in_process_worker import in_process

from grenslan.extraction import families, ocr_provider
from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Detected, HostFailure, parse_frame
from grenslan.service import recheck
from grenslan.service.documents import Inspection
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

LIMIT = 32 << 20
PROCESSING = {
    "method": "render",
    "kind": "deterministic",
    "provider": "pdf",
    "performed_at": "2027-01-15T08:00:00Z",
    "material_configuration": [{"name": "implementation_version", "value": "1"}],
}


async def detect(data: bytes, media_type: str, **kwargs: Any) -> Detected | HostFailure:
    """Detection by the worker's own code, run in this process."""
    reply, attachments = handle({"operation": "detect", "media_type": media_type, "max_items": 1000}, data)
    found = parse_frame(encode_reply(reply, attachments), max_items=1000)
    assert isinstance(found, Detected | HostFailure), found
    return found


async def image_tools(
    h: Harness, monkeypatch: pytest.MonkeyPatch, *, tesseract: bool = False, image: bool = True
) -> tuple[Inspection, Derivations, Uploads]:
    """The documents core, derivations and uploads over native text, with ``image`` the image processor and with
    ``tesseract`` an OCR instance named ``reader``."""
    monkeypatch.setattr(families, "run_extraction", in_process)
    monkeypatch.setattr(ocr_provider, "run_extraction", in_process)
    monkeypatch.setattr(recheck, "run_extraction", in_process)
    data = provider_data(pdf=False, max_input_bytes=LIMIT, max_output_bytes=LIMIT, max_memory_bytes=1 << 30)
    if image:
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
    providing = await started(data)
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(max_bytes=LIMIT), detect=detect)
    return core(h, providing, derivations), derivations, uploads


async def image_original(
    h: Harness, data: bytes, media_type: str, *, label: str | None = None, context: Any = APP_A
) -> str:
    """The URI of ``data`` uploaded as an original."""
    return await upload(h, data, label=label, context=context, media_type=media_type)


async def derived_image(h: Harness, original_uri: str, data: bytes, media_type: str = "image/png") -> dict[str, Any]:
    """The descriptor of ``data`` published as an image derived from the original ``original_uri`` names."""
    published = await h.store.publish_derived(
        invocation_for(APP_A, "document_render"),
        original_uri.rsplit("/", 1)[1],
        data,
        representation="image",
        media_type=media_type,
        processing=PROCESSING,
    )
    assert published.artifact is not None, published.issue
    return published.artifact
