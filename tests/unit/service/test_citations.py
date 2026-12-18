"""Owner-scoped citations that last as long as the store remembers their artifact (TC-038, TC-037, AD-392, T-414)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from artifact_support import (
    APP_A,
    APP_B,
    LIFETIME_SECONDS,
    Harness,
    _validator,
    assert_valid,
    chunks,
    facts,
    invocation,
    make_harness,
)

from grenslan.contracts.envelope import Issue
from grenslan.extraction.replies import Block, Document
from grenslan.extraction.representation import Representation
from grenslan.service import citations as citations_module
from grenslan.service.artifacts import ArtifactRefused
from grenslan.service.citations import CitationIndex
from grenslan.service.locating import HeldText

pytestmark = pytest.mark.gate("A-G04")

CITATION_SCHEMA = _validator("Citation")
TEXT = "Water runs downhill.\n\nRivers carry it."
PROCESSING = {
    "method": "native",
    "kind": "deterministic",
    "provider": "text",
    "performed_at": "2027-01-15T08:00:00Z",
    "material_configuration": [],
}
LOCATOR: dict[str, Any] = {"type": "paragraph", "paragraph": 1, "character_range": {"start": 0, "end": 5}}


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return make_harness(tmp_path)


async def held_text(h: Harness, context: Any = APP_A) -> HeldText:
    capture = h.store.open_capture(context, facts())
    original = await h.store.publish(invocation(context), capture, chunks([b"<p>x</p>"]), media_type="text/html")
    assert original.artifact is not None
    text = await h.store.publish_derived(
        invocation(context),
        original.artifact["artifact_id"],
        TEXT.encode(),
        representation="text",
        media_type="text/plain",
        processing=PROCESSING,
    )
    assert text.artifact is not None
    document = Document(
        "html",
        {},
        (Block("paragraph", "Water runs downhill."), Block("paragraph", "Rivers carry it.")),
        (),
        (),
        (),
        False,
    )
    wire = h.store.capture_of(context, original.artifact["artifact_id"])
    assert wire is not None
    return HeldText(text.artifact, wire, Representation.of(document))


def cite(index: CitationIndex, held: HeldText, locator: dict[str, Any], excerpt: str) -> dict[str, Any]:
    answer = index.mint(APP_A, held, locator, excerpt)
    assert answer is not None
    return answer


def unknown_issue(index: CitationIndex, context: Any = APP_A) -> Issue:
    answer = index.resolve(context, "cit_neverissued")
    assert isinstance(answer, Issue)
    return answer


async def test_mint_is_idempotent_per_artifact_and_locator(h: Harness) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    first = cite(index, held, LOCATOR, "Water")
    again = cite(index, held, dict(LOCATOR), "Water")
    other = cite(index, held, {"type": "paragraph", "paragraph": 2}, "Rivers carry it.")
    assert first["citation_id"] == again["citation_id"] != other["citation_id"]
    assert len(index) == 2


async def test_resolve_returns_identity_and_excerpt_while_available(h: Harness) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    minted = cite(index, held, LOCATOR, "Water")
    resolved = index.resolve(APP_A, minted["citation_id"])
    assert isinstance(resolved, dict)
    assert_valid(CITATION_SCHEMA, resolved)
    assert resolved == minted
    assert resolved["artifact_id"] == held.artifact["artifact_id"]
    assert resolved["representation"] == "text"
    assert resolved["source_id"] == held.capture["source_id"]
    assert resolved["capture_id"] == held.capture["capture_id"]
    assert resolved["captured_at"] == held.capture["captured_at"]
    assert resolved["source_url"] == held.capture["final_url"]
    assert resolved["locator"] == LOCATOR
    assert resolved["excerpt"] == "Water"
    assert resolved["sha256"] == held.artifact["sha256"]
    assert resolved["processing"] == held.artifact["processing"]
    assert resolved["availability"] == "available"


@pytest.mark.parametrize("ending", ["released", "expired", "corrupt"])
async def test_an_ended_artifact_answers_without_excerpt(h: Harness, ending: str) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    artifact_id = held.artifact["artifact_id"]
    minted = cite(index, held, LOCATOR, "Water")
    if ending == "released":
        h.store.release(APP_A, artifact_id)
    elif ending == "expired":
        h.clock.advance(LIFETIME_SECONDS + 1)
    else:
        path = h.store._live[artifact_id].blob.path
        path.chmod(0o600)
        path.write_bytes(b"tampered")
        path.chmod(0o400)
        with pytest.raises(ArtifactRefused):
            async with h.store.deliver(APP_A, artifact_id):
                pass
    resolved = index.resolve(APP_A, minted["citation_id"])
    assert isinstance(resolved, dict)
    assert_valid(CITATION_SCHEMA, resolved)
    assert resolved["availability"] == {"released": "unavailable", "expired": "expired", "corrupt": "corrupt"}[ending]
    assert "excerpt" not in resolved
    for name in ("source_id", "capture_id", "captured_at", "artifact_id", "locator"):
        assert resolved[name] == minted[name]


async def test_foreign_and_forgotten_ids_answer_as_unknown(h: Harness) -> None:
    index = CitationIndex(h.store)
    mine = cite(index, await held_text(h), LOCATOR, "Water")
    foreign = index.resolve(APP_B, mine["citation_id"])
    assert foreign == unknown_issue(index, APP_B) == unknown_issue(index)
    forgotten = cite(index, await held_text(h), LOCATOR, "Water")
    h.clock.advance(LIFETIME_SECONDS + 1)
    h.store.expire()
    h.clock.advance(LIFETIME_SECONDS + 1)
    h.store.expire()
    assert index.resolve(APP_A, forgotten["citation_id"]) == unknown_issue(index)


async def test_forgetting_drops_records(h: Harness) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    cite(index, held, LOCATOR, "Water")
    assert len(index) == 1
    h.reach.replace()
    assert len(index) == 0


async def test_mint_of_a_forgotten_artifact_keeps_nothing(h: Harness) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    h.reach.replace()
    assert index.mint(APP_A, held, LOCATOR, "Water") is None
    assert len(index) == 0


async def test_restart_answers_unknown(h: Harness, tmp_path: Path) -> None:
    minted = cite(CitationIndex(h.store), await held_text(h), LOCATOR, "Water")
    (tmp_path / "after").mkdir()
    restarted = make_harness(tmp_path / "after")
    fresh = CitationIndex(restarted.store)
    assert fresh.resolve(APP_A, minted["citation_id"]) == unknown_issue(fresh)


async def test_per_artifact_bound_drops_the_oldest(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(citations_module, "MAX_PER_ARTIFACT", 2)
    index = CitationIndex(h.store)
    held = await held_text(h)
    first = cite(index, held, {"type": "paragraph", "paragraph": 1}, "a")
    cite(index, held, {"type": "paragraph", "paragraph": 2}, "b")
    cite(index, held, {"type": "whole"}, "c")
    assert index.resolve(APP_A, first["citation_id"]) == unknown_issue(index)
    assert len(index) == 2


async def test_total_bound_drops_the_least_recently_used(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(citations_module, "MAX_CITATIONS", 2)
    index = CitationIndex(h.store)
    held = await held_text(h)
    first = cite(index, held, {"type": "paragraph", "paragraph": 1}, "a")
    second = cite(index, held, {"type": "paragraph", "paragraph": 2}, "b")
    assert not isinstance(index.resolve(APP_A, first["citation_id"]), Issue)
    cite(index, held, {"type": "whole"}, "c")
    assert index.resolve(APP_A, second["citation_id"]) == unknown_issue(index)
    assert not isinstance(index.resolve(APP_A, first["citation_id"]), Issue)
    assert len(index) == 2


async def test_preview_is_the_same_size_and_keeps_nothing(h: Harness) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    previewed = index.preview(APP_A, held, LOCATOR, "Water")
    assert previewed is not None
    assert len(index) == 0
    made = cite(index, held, LOCATOR, "Water")
    assert len(json.dumps(previewed)) == len(json.dumps(made))
    assert index.preview(APP_A, held, LOCATOR, "Water") == made


async def test_mint_refused_for_one_context_keeps_the_owners_citation(h: Harness) -> None:
    index = CitationIndex(h.store)
    held = await held_text(h)
    made = cite(index, held, LOCATOR, "Water")
    unfetching = dataclasses.replace(APP_A, permissions=APP_A.permissions - {"artifact_get"})
    assert index.mint(unfetching, held, {"type": "whole"}, "x") is None
    assert index.mint(unfetching, held, LOCATOR, "Water") is None
    assert index.resolve(APP_A, made["citation_id"]) == made
