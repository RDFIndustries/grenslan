"""``document_read`` with ``interpretation``: originals first, then each unit's generated reading (TC-057, PC-049).

A call returns, unit by unit, the unit's deterministic text followed by one
generated item naming its provider and model; the output limit is fitted over
whole units and the continuation resumes at the first unit not returned. When
interpretation cannot be served, the deterministic text is returned with the
reason and nothing is sent (T-387, T-430, T-457).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from artifact_support import Harness, make_harness
from document_support import Detector, call, core, provider_data, started, upload
from pdf_support import PdfWorker, recognize_with

from grenslan.extraction import families
from grenslan.extraction.replies import Detected
from grenslan.service.document_tools import DocumentFindHandler, DocumentReadHandler
from grenslan.service.intelligence import Interpreter
from grenslan.service.profiles import profile_tools
from grenslan.service.representations import Derivations
from grenslan.service.uploads import Uploads, UploadSettings

from intelligence_fixtures import add_intelligence, disclosure
from model_fixtures import ModelServer, Reply, model_server

pytestmark = pytest.mark.gate("A-G06", "A-G08")

HOLDER_PERMISSIONS = frozenset({"document_read", "document_find", "artifact_get", "intelligence"})
SUMMARY = {"capability": "summarization"}


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


@pytest.fixture
def servers() -> Iterator[tuple[ModelServer, ModelServer]]:
    with model_server("ollama") as a, model_server("openai") as b:
        yield a, b


class Tools:
    def __init__(self, h: Harness, providing: Any, config: Any, detected: str) -> None:
        derivations = Derivations(h.store, providing)
        shared = core(h, providing, derivations)
        uploads = Uploads(h.store, UploadSettings(), detect=Detector(Detected(detected)))
        interpreter = Interpreter(providing, config, profile=profile_tools("full"))
        self.read = DocumentReadHandler(shared, derivations, uploads, interpreter=interpreter)
        self.find = DocumentFindHandler(shared, derivations, uploads)


async def setup(
    h: Harness,
    monkeypatch: pytest.MonkeyPatch,
    servers: tuple[ModelServer, ModelServer],
    *,
    pdf: bool = True,
    **kw: Any,
) -> tuple[Tools, str]:
    async def confined(*args: object) -> None:
        return None

    worker = PdfWorker()
    monkeypatch.setattr(families, "confinement_problem", confined)
    monkeypatch.setattr(families, "run_extraction", worker)
    recognize_with(monkeypatch, worker)
    a, b = servers
    data = add_intelligence(
        provider_data(pdf=True), {"model-a": (a, "ollama"), "model-b": (b, "openai-compatible")}, **kw
    )
    providing = await started(data)
    from grenslan.config.provider_config import validate_provider_config
    from grenslan.providers.builtin import builtin_registry

    config = validate_provider_config(data, builtin_registry().specs())
    tools = Tools(h, providing, config, "pdf" if pdf else "html")
    if pdf:
        uri = await upload(h, b"%PDF-1.7 stand-in", label="report.pdf", media_type="application/pdf")
    else:
        text = "Der Fluss stieg.\n\nDie Brücke hielt.\n\nNiemand wurde verletzt."
        uri = await upload(h, text.encode(), label="note.txt", media_type="text/plain")
    return tools, uri


def holder(**changes: Any) -> Any:
    import dataclasses

    from artifact_support import APP_A

    return dataclasses.replace(APP_A, permissions=changes.get("permissions", HOLDER_PERMISSIONS | APP_A.permissions))


def generated(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in content if item["processing"]["kind"] == "generated"]


def codes(outcome: Any) -> list[str]:
    return [issue.code.value for issue in outcome.issues]


async def test_summaries_follow_each_page_of_original_text(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    a, _ = servers
    a.script(
        Reply.text("Summary one.", model="m"),
        Reply.text("Summary two.", model="m"),
        Reply.text("Summary three.", model="m"),
    )
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1, 2, 3]},
                         interpretation=SUMMARY)  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    content = outcome.result["content"]
    kinds = [(item["processing"]["kind"], item["locator"].get("page")) for item in content]
    assert kinds == [
        ("deterministic", 1), ("deterministic", 1), ("generated", 1),
        ("deterministic", 2), ("deterministic", 2), ("generated", 2),
        ("deterministic", 3), ("deterministic", 3), ("generated", 3),
    ]  # fmt: skip
    first = generated(content)[0]
    assert first["text"] == "Summary one."
    assert first["locator"] == {"type": "page", "page": 1}
    processing = first["processing"]
    assert (processing["method"], processing["provider"], processing["model"]) == ("summarization", "model-a", "m")
    assert first["artifact"]["representation"] == "text"
    assert first["artifact"]["parent_artifact_ids"] == [content[0]["artifact"]["parent_artifact_ids"][0]]
    (sent,) = a.chat_bodies()[:1]
    assert "Body of page 1" in str(sent)
    assert "Body of page 2" not in str(sent)


async def test_translation_returns_the_original_and_a_separate_translation(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers, pdf=False)
    servers[0].script(Reply.text("The river rose. The bridge held. Nobody was hurt."))
    interpretation = {"capability": "translation", "target_language": "en"}
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, interpretation=interpretation)
    assert outcome.status.value == "completed", outcome.issues
    content = outcome.result["content"]
    assert [item["text"] for item in content[:3]] == [
        "Der Fluss stieg.",
        "Die Brücke hielt.",
        "Niemand wurde verletzt.",
    ]
    (translated,) = generated(content)
    assert translated["processing"]["target_language"] == "en"
    assert translated["text"].startswith("The river rose.")


async def test_an_output_limit_returns_whole_units_and_continues_at_the_next(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    a, _ = servers
    a.default = Reply.text("S" * 1500)
    arguments = {"artifact_uri": uri, "selection": {"pages": [1, 2, 3]}, "interpretation": SUMMARY,
                 "execution": {"max_output_bytes": 9000}}  # fmt: skip
    first = await call(t.read, "document_read", holder(), **arguments)
    assert first.result is not None, first.issues
    pages = {item["locator"]["page"] for item in first.result["content"]}
    assert pages == {1}
    assert first.result["continuation"]
    second = await call(t.read, "document_read", holder(), **arguments, continuation=first.result["continuation"])
    assert {item["locator"]["page"] for item in second.result["content"]} == {2}
    assert "Body of page 1" not in str(second.result["content"])


async def test_without_the_permission_the_text_is_returned_and_nothing_is_sent(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    outcome = await call(t.read, "document_read", artifact_uri=uri, selection={"pages": [1]}, interpretation=SUMMARY)
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["access_restricted"]
    assert [item["text"] for item in outcome.result["content"]] == ["Page 1", "Body of page 1 names Ohm Ω."]
    assert (servers[0].chats, servers[1].chats) == ([], [])


async def test_with_intelligence_off_the_text_is_returned_as_unsupported(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers, enabled=False)
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1]},
                         interpretation=SUMMARY)  # fmt: skip
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["unsupported_capability"]
    assert generated(outcome.result["content"]) == []


async def test_when_every_instance_fails_the_text_is_returned_with_each_failure(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    a, b = servers
    a.default = Reply.status_only(503)
    b.default = Reply.status_only(503)
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1]},
                         interpretation=SUMMARY)  # fmt: skip
    assert outcome.status.value == "partial"
    assert [(issue.code.value, issue.provider) for issue in outcome.issues] == [
        ("provider_unavailable", "model-a"), ("provider_unavailable", "model-b")
    ]  # fmt: skip
    assert len(outcome.result["content"]) == 2
    assert "page 1" in outcome.result["coverage"]["description"]


async def test_a_disclosure_scope_without_document_content_sends_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    closed = disclosure(allow_document_content=False)
    t, uri = await setup(harness, monkeypatch, servers, scopes={"model-a": closed, "model-b": closed})
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1]},
                         interpretation=SUMMARY)  # fmt: skip
    assert codes(outcome) == ["access_restricted"]
    assert (servers[0].chats, servers[1].chats) == ([], [])


async def test_generated_output_is_never_reused(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    for _ in range(2):
        await call(
            t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1]}, interpretation=SUMMARY
        )
    assert len(servers[0].chats) == 2


async def test_find_never_matches_generated_text(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    servers[0].script(Reply.text("Zanzibar appears only in the summary."))
    await call(t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1]}, interpretation=SUMMARY)
    found = await call(t.find, "document_find", holder(), artifact_uri=uri, query="Zanzibar")
    assert found.result["matches"] == []


async def test_vision_reads_each_rendered_page(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers)
    a, _ = servers
    a.script(Reply.text("A red page."), Reply.text("Another red page."))
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, selection={"pages": [1, 2]},
                         interpretation={"capability": "vision"})  # fmt: skip
    assert outcome.status.value == "completed", outcome.issues
    readings = generated(outcome.result["content"])
    assert [item["locator"] for item in readings] == [{"type": "page", "page": 1}, {"type": "page", "page": 2}]
    assert [item["processing"]["method"] for item in readings] == ["vision", "vision"]
    bodies = a.chat_bodies()
    assert [len(body["messages"][1]["images"]) for body in bodies] == [1, 1]
    assert all("Body of page" not in str(body) for body in bodies)


async def test_vision_on_a_document_without_pages_sends_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers, pdf=False)
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, interpretation={"capability": "vision"})
    assert outcome.status.value == "partial"
    assert codes(outcome) == ["unsupported_capability"]
    assert "rendered" in outcome.issues[0].message
    assert outcome.result["content"][0]["text"] == "Der Fluss stieg."
    assert (servers[0].chats, servers[1].chats) == ([], [])


async def test_a_token_from_the_text_alone_is_refused_once_interpretation_is_served(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers, pdf=False)
    without = holder(permissions=HOLDER_PERMISSIONS - {"intelligence"})
    first = await call(t.read, "document_read", without, artifact_uri=uri, interpretation=SUMMARY, max_chars=10)
    assert first.status.value == "partial"
    token = first.result["continuation"]
    served = await call(t.read, "document_read", holder(), artifact_uri=uri, interpretation=SUMMARY, max_chars=10,
                        continuation=token)  # fmt: skip
    assert served.status.value == "failed"
    assert codes(served) == ["invalid_request"]
    assert (servers[0].chats, servers[1].chats) == ([], [])


async def test_a_token_from_an_interpreted_read_is_refused_once_interpretation_is_not(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    t, uri = await setup(harness, monkeypatch, servers, pdf=False, limits={"model-a": {"timeout_ms": 5000,
                         "max_input_bytes": 24}})  # fmt: skip
    first = await call(t.read, "document_read", holder(), artifact_uri=uri, interpretation=SUMMARY, max_chars=10)
    token = first.result["continuation"]
    without = holder(permissions=HOLDER_PERMISSIONS - {"intelligence"})
    refused = await call(t.read, "document_read", without, artifact_uri=uri, interpretation=SUMMARY, max_chars=10,
                         continuation=token)  # fmt: skip
    assert refused.status.value == "failed"
    assert codes(refused) == ["invalid_request"]


async def test_a_paragraph_over_the_input_limit_keeps_its_text_without_a_reading(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer]
) -> None:
    limits = {name: {"timeout_ms": 5000, "max_input_bytes": 20} for name in ("model-a", "model-b")}
    t, uri = await setup(harness, monkeypatch, servers, pdf=False, limits=limits)
    outcome = await call(t.read, "document_read", holder(), artifact_uri=uri, interpretation=SUMMARY)
    assert outcome.status.value == "partial"
    assert "resource_limit" in codes(outcome)
    texts = [item["text"] for item in outcome.result["content"] if item["processing"]["kind"] != "generated"]
    assert "Niemand wurde verletzt." in " ".join(texts)
    assert len(servers[0].chats) + len(servers[1].chats) == 2


@pytest.mark.parametrize("vision", [False, True])
async def test_another_applications_document_is_never_sent(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, servers: tuple[ModelServer, ModelServer], vision: bool
) -> None:
    import dataclasses

    from artifact_support import APP_B

    t, uri = await setup(harness, monkeypatch, servers)
    stranger = dataclasses.replace(APP_B, permissions=HOLDER_PERMISSIONS | APP_B.permissions)
    capability = {"capability": "vision"} if vision else SUMMARY
    outcome = await call(t.read, "document_read", stranger, artifact_uri=uri, selection={"pages": [1]},
                         interpretation=capability)  # fmt: skip
    assert outcome.status.value == "failed"
    assert codes(outcome) == ["not_found"]
    assert (servers[0].chats, servers[1].chats) == ([], [])
