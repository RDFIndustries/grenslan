"""The Office processor through the service, with the parser worker's own code run in this process."""

from __future__ import annotations

from typing import Any

from document_support import Detector, core, provider_data, started, upload

from grenslan.extraction import families
from grenslan.extraction.host import handle
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import Detected, parse_frame
from grenslan.service.document_tools import (
    DocumentFindHandler,
    DocumentInspectHandler,
    DocumentMediaHandler,
    DocumentReadHandler,
    DocumentRenderHandler,
    DocumentTablesHandler,
)
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


class InProcessWorker:
    """Answers as the confined parser worker would, by running its request handler here; every call recorded."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, media_type: str, format: str | None, body: bytes, **kwargs: Any) -> Any:
        limits = kwargs["limits"]
        self.calls.append({"format": format, **kwargs})
        header: dict[str, Any] = {
            **(kwargs.get("fields") or {}),
            "operation": kwargs.get("operation", "parse"),
            "media_type": media_type,
            "max_items": limits.items,
            "max_recursion": limits.recursion,
            "max_output": limits.output_bytes,
        }
        if limits.pixels is not None:
            header["max_pixels"] = limits.pixels
        if limits.expansion_bytes is not None:
            header["max_expansion"] = limits.expansion_bytes
        if format is not None:
            header["format"] = format
        reply, attachments = handle(header, body)
        return parse_frame(encode_reply(reply, attachments), max_items=limits.items)

    def parsed(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call.get("operation", "parse") == "parse"]


class OfficeTools:
    def __init__(self, derivations: Derivations, shared: Any, uploads: Uploads) -> None:
        self.derivations = derivations
        self.inspect = DocumentInspectHandler(shared, derivations, uploads)
        self.read = DocumentReadHandler(shared, derivations, uploads)
        self.find = DocumentFindHandler(shared, derivations, uploads)
        self.tables = DocumentTablesHandler(shared, derivations, uploads)
        self.render = DocumentRenderHandler(shared, derivations, uploads)
        self.media = DocumentMediaHandler(shared, derivations, uploads)


async def office_setup(
    h: Any, monkeypatch: Any, format: str, data: bytes, **limits: int
) -> tuple[OfficeTools, str, InProcessWorker]:
    """The document tools over an uploaded ``format`` file, with the ``office`` processor after native text."""

    async def confined(*args: object) -> None:
        return None

    worker = InProcessWorker()
    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    configured = provider_data(pdf=False)
    configured["providers"]["office"] = {
        "family": "content",
        "implementation": "office",
        "enabled": True,
        "limits": limits,
    }
    configured["routing"]["content"] = ["text", "office"]
    providing = await started(configured)
    derivations = Derivations(h.store, providing)
    uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected(format)))
    tools = OfficeTools(derivations, core(h, providing, derivations), uploads)
    uri = await upload(h, data, label=f"file.{format}", media_type=MEDIA_TYPES[format])
    return tools, uri, worker
