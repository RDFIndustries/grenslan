"""Wire schemas for the browser session and page state a capture came from (TC-061)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[3] / "docs" / "contracts"
REGISTRY: dict[str, Any] = json.loads((CONTRACTS / "TOOL_SCHEMAS.json").read_text(encoding="utf-8"))

CAPTURE = {
    "source_id": "s-1",
    "capture_id": "c-1",
    "origin": "web",
    "requested_url": "https://example.test/page",
    "final_url": "https://example.test/page",
    "captured_at": "2026-12-07T10:00:00Z",
    "method": "browser",
    "cache_status": "live",
}
ARTIFACT = {
    "artifact_id": "a-1",
    "uri": "grenslan://artifacts/a-1",
    "representation": "original",
    "media_type": "image/png",
    "size_bytes": 4,
    "sha256": "9f64a747e1b97f131fabb6b447296c9b6f0201e79fb3c5356e6c77e89b6a806a",
    "created_at": "2026-12-07T10:00:00Z",
    "expires_at": "2026-12-08T10:00:00Z",
    "availability": "available",
    "source_id": "s-1",
    "capture_id": "c-1",
}


def validator(name: str) -> Draft202012Validator:
    schema = {"$schema": REGISTRY["$schema"], "$defs": REGISTRY["$defs"], **REGISTRY["$defs"][name]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


def test_a_browser_capture_carries_its_session_and_page_state() -> None:
    capture = {**CAPTURE, "browser": {"browser_session_id": "bs_1", "page_state_id": "ps_1"}}
    assert list(validator("Capture").iter_errors(capture)) == []


def test_a_capture_may_name_a_session_without_a_page_state() -> None:
    capture = {**CAPTURE, "browser": {"browser_session_id": "bs_1"}}
    assert list(validator("Capture").iter_errors(capture)) == []


@pytest.mark.parametrize(
    "browser",
    [
        {},
        {"page_state_id": "ps_1"},
        {"browser_session_id": "bs_1", "tab": "1"},
        {"browser_session_id": ""},
        {"browser_session_id": "bs_1", "page_state_id": ""},
        {"browser_session_id": "b" * 513},
        {"browser_session_id": "bs_1", "page_state_id": "p" * 513},
    ],
)
def test_browser_provenance_is_closed_and_bounded(browser: dict[str, Any]) -> None:
    assert list(validator("Capture").iter_errors({**CAPTURE, "browser": browser})) != []


def test_artifact_get_may_return_the_capture() -> None:
    capture = {**CAPTURE, "browser": {"browser_session_id": "bs_1", "page_state_id": "ps_1"}}
    assert list(validator("artifact_get_result").iter_errors({"artifact": ARTIFACT, "capture": capture})) == []
    assert list(validator("artifact_get_result").iter_errors({"capture": capture})) != []


def test_the_registry_counts_129_definitions() -> None:
    assert len(REGISTRY["$defs"]) == 129
