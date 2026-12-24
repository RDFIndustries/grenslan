"""Wire and configuration schemas for files a browser action downloads (TC-060)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[3] / "docs" / "contracts"
REGISTRY: dict[str, Any] = json.loads((CONTRACTS / "TOOL_SCHEMAS.json").read_text(encoding="utf-8"))
CONFIG: dict[str, Any] = json.loads((CONTRACTS / "PROVIDER_CONFIG_SCHEMA.json").read_text(encoding="utf-8"))
PROVIDER_SOURCES = {
    "contract": CONTRACTS / "PROVIDER_INTERFACES.py",
    "package": Path(__file__).resolve().parents[3] / "src" / "grenslan" / "providers" / "contract.py",
}

PAGE = {
    "browser_session_id": "bs-1",
    "page_state_id": "ps-1",
    "url": "https://example.test/page",
    "observed_at": "2026-12-06T10:00:00Z",
    "complete": True,
}
ITEM = {
    "artifact": {
        "artifact_id": "a-1",
        "uri": "grenslan://artifacts/a-1",
        "representation": "original",
        "media_type": "application/octet-stream",
        "size_bytes": 4,
        "sha256": "9f64a747e1b97f131fabb6b447296c9b6f0201e79fb3c5356e6c77e89b6a806a",
        "created_at": "2026-12-06T10:00:00Z",
        "expires_at": "2026-12-07T10:00:00Z",
        "availability": "available",
        "source_id": "s-1",
        "capture_id": "c-1",
    },
    "capture": {
        "source_id": "s-1",
        "capture_id": "c-1",
        "origin": "web",
        "requested_url": "https://example.test/file.bin",
        "final_url": "https://example.test/file.bin",
        "captured_at": "2026-12-06T10:00:00Z",
        "method": "browser",
        "cache_status": "live",
    },
}


def result_validator(name: str) -> Draft202012Validator:
    schema = {"$schema": REGISTRY["$schema"], "$defs": REGISTRY["$defs"], **REGISTRY["$defs"][name]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


def test_an_interact_result_with_a_download_validates() -> None:
    validator = result_validator("browser_interact_result")
    assert validator.is_valid({"page": PAGE, "effect": "observed", "downloads": [ITEM]})


def test_a_navigate_result_may_carry_downloads_without_a_page() -> None:
    validator = result_validator("browser_navigate_result")
    assert validator.is_valid({"downloads": [ITEM]})
    assert validator.is_valid({"page": PAGE})
    assert not validator.is_valid({})


@pytest.mark.parametrize("name", ["browser_interact_result", "browser_navigate_result"])
def test_an_empty_downloads_array_is_invalid(name: str) -> None:
    result: dict[str, Any] = {"page": PAGE, "downloads": []}
    if name == "browser_interact_result":
        result["effect"] = "none"
    assert not result_validator(name).is_valid(result)


@pytest.mark.parametrize("missing", ["artifact", "capture"])
def test_a_download_item_needs_both_artifact_and_capture(missing: str) -> None:
    item = {key: value for key, value in ITEM.items() if key != missing}
    assert not result_validator("browser_navigate_result").is_valid({"downloads": [item]})


@pytest.mark.parametrize("field", ["max_downloads_per_action", "max_action_bytes"])
def test_browser_settings_accept_download_limits(field: str) -> None:
    schema = {"$schema": CONFIG["$schema"], "$defs": CONFIG["$defs"], **CONFIG["$defs"]["BrowserSettings"]}
    validator = Draft202012Validator(schema)
    assert field in CONFIG["$defs"]["BrowserSettings"]["properties"]
    assert field not in CONFIG["$defs"]["BrowserSettings"]["required"]
    errors = [e for e in validator.iter_errors({field: 8}) if e.validator != "required"]
    assert errors == []
    errors = [e for e in validator.iter_errors({field: 0}) if e.validator != "required"]
    assert errors != []


def _download_surface(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in {"BrowserDownload", "DownloadAccess"}:
            found[node.name] = ast.dump(
                ast.Module(body=[n for n in node.body if not isinstance(n, ast.Expr)], type_ignores=[])
            )
            found[node.name + ".bases"] = [ast.dump(b) for b in node.bases]
            found[node.name + ".decorators"] = [ast.dump(d) for d in node.decorator_list]
    return found


def test_provider_contract_copies_match() -> None:
    contract = _download_surface(PROVIDER_SOURCES["contract"])
    package = _download_surface(PROVIDER_SOURCES["package"])
    assert set(contract) >= {"BrowserDownload", "DownloadAccess"}
    assert contract == package
    assert "generated_by_page" in contract["BrowserDownload"]
    assert "stage_download" in contract["DownloadAccess"]
    assert "runtime_checkable" in contract["DownloadAccess.decorators"][0]
