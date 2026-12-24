"""The format matrix in DOCUMENTS-VALIDATION.md agrees with what the registered providers declare (T-400)."""

from __future__ import annotations

import copy
import typing
from pathlib import Path

import pytest

from grenslan.config.loader import read_config_data
from grenslan.config.provider_config import validate_provider_config
from grenslan.intelligence import model_ocr
from grenslan.network.backend import system_resolver
from grenslan.providers.builtin import builtin_implementations, builtin_registry
from grenslan.providers.contract import Format

pytestmark = pytest.mark.gate("D-G02")

DOCUMENT = Path(__file__).parents[3] / "docs" / "implementation" / "DOCUMENTS-VALIDATION.md"
SAMPLE = Path(__file__).parents[3] / "examples" / "providers.yaml"
COLUMNS = ("inspect", "read", "find", "tables", "render", "media", "ocr", "transform", "provider")


def matrix() -> dict[str, dict[str, str]]:
    section = DOCUMENT.read_text().split("## 1. Format matrix", 1)[1].split("\n## ", 1)[0]
    rows: dict[str, dict[str, str]] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != len(COLUMNS) + 1 or cells[0] in ("Format", "") or set(cells[0]) == {"-"}:
            continue
        rows[cells[0]] = dict(zip(COLUMNS, cells[1:], strict=True))
    return rows


def declared_inspection() -> dict[str, str]:
    """Each format some built-in content provider declares ``content.inspect`` for, with that provider's id."""
    return declared("content.inspect")


def declared(capability: str) -> dict[str, str]:
    """Each format some built-in content provider declares ``capability`` for, with that provider's id."""
    registry = builtin_registry()
    found: dict[str, str] = {}
    for implementation in builtin_implementations():
        if implementation.family != "content":
            continue
        data = copy.deepcopy(read_config_data(SAMPLE))
        data["providers"]["one"] = {
            "family": "content",
            "implementation": implementation.implementation_id,
            "enabled": True,
            "limits": {},
        }
        data["routing"]["content"] = ["one"]
        config = validate_provider_config(data, registry.specs())
        _, description = registry.create("one", config, resolver=system_resolver)
        for item in description.capabilities:
            if item.capability == capability:
                found.update(dict.fromkeys(item.formats, implementation.implementation_id))
    return found


def test_every_format_has_a_row() -> None:
    assert sorted(matrix()) == sorted(typing.get_args(Format))


def test_format_matrix_matches_the_declarations() -> None:
    rows = matrix()
    declared = declared_inspection()
    supported = {name: row["provider"] for name, row in rows.items() if row["inspect"] == "supported"}
    assert supported == declared


def test_every_state_is_known() -> None:
    allowed = {"supported", "n/a"} | {f"planned (D0{number})" for number in range(2, 6)}
    for name, row in matrix().items():
        for column in COLUMNS[:-1]:
            assert row[column] in allowed, (name, column, row[column])


@pytest.mark.parametrize(
    ("column", "capability"),
    [
        ("read", "content.read"),
        ("find", "content.find"),
        ("tables", "content.tables"),
        ("transform", "content.transform"),
    ],
)
def test_read_find_tables_and_transform_match_the_declarations(column: str, capability: str) -> None:
    supported = {name for name, row in matrix().items() if row[column] == "supported"}
    assert supported == set(declared(capability))


def test_the_ocr_column_matches_what_ocr_providers_recognize() -> None:
    registry = builtin_registry()
    found: set[str] = set()
    for implementation in builtin_implementations():
        if implementation.family != "ocr" or implementation.implementation_id == model_ocr.IMPLEMENTATION_ID:
            continue
        data = copy.deepcopy(read_config_data(SAMPLE))
        data["providers"]["one"] = {
            "family": "ocr",
            "implementation": implementation.implementation_id,
            "enabled": True,
            "limits": {},
            "ocr": {"model_assisted": False},
        }
        data["routing"]["ocr"] = ["one"]
        config = validate_provider_config(data, registry.specs())
        _, description = registry.create("one", config, resolver=system_resolver)
        for item in description.capabilities:
            if item.capability == "ocr.recognize":
                found.update(item.formats)
    supported = {name for name, row in matrix().items() if row["ocr"] == "supported"}
    assert supported == found
    # Model-assisted OCR reads through an intelligence instance and only when a call opts in; it adds no format.
    assert set(model_ocr.FORMATS) <= found
