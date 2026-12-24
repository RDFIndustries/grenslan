"""Runtime provider types preserve the adopted declarations exactly (PC-055)."""

from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import sys
import typing
from pathlib import Path
from types import ModuleType

import pytest

from grenslan.providers import contract

SPEC_PATH = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "PROVIDER_INTERFACES.py"

RECORDS = [
    "Issue", "ProviderResult", "CapabilityDeclaration", "ProviderDescription", "Health", "Limits", "InputResource",
    "StagedResource", "HoldAdmission", "ProviderExecutionContext", "LifecycleContext", "Range", "Region", "Locator",
    "Heading", "Metadata", "SearchRequest", "ConstraintDisposition", "Discovery", "SearchResult", "RetrievalRequest",
    "RetrievalResult", "Link", "BrowserPersona", "BrowserProfile", "BrowserSessionRequest", "BrowserSession",
    "Navigation", "BrowserDownload", "BrowserPage", "ObservationRequest", "Element", "BrowserRepresentation",
    "Observation", "Scroll", "Click", "Fill", "Select", "Press", "InteractionRequest", "InteractionResult",
    "ScreenshotRequest", "Screenshot", "EngineLaunch", "EngineHandle", "Selection", "Coverage", "Processing",
    "Passage", "ContentRequest", "StructureNode", "ImageInfo", "Inspection", "ReadRequest", "ReadResult",
    "FindRequest", "Match", "FindResult", "IntelligenceRequest", "IntelligenceResult",
]  # fmt: skip
PROTOCOLS = [
    "Cancellation", "ResourceAccess", "OriginGate", "Provider", "SearchProvider", "RetrievalProvider",
    "BrowserProvider", "BrowserEngine", "BrowserController", "ContentProcessor", "InspectProcessor", "ReadProcessor",
    "FindProcessor", "IntelligenceProvider",
]  # fmt: skip
ALIASES = [
    "Identifier", "Scalar", "ScalarFields", "Family", "ProviderState", "Outcome", "Format", "Category",
    "Freshness", "Method", "Capability", "IssueCode", "Action",
]  # fmt: skip


@pytest.fixture(scope="module")
def spec() -> ModuleType:
    loader_spec = importlib.util.spec_from_file_location("adopted_provider_interfaces", SPEC_PATH)
    assert loader_spec is not None
    assert loader_spec.loader is not None
    module = importlib.util.module_from_spec(loader_spec)
    sys.modules[loader_spec.name] = module
    try:
        loader_spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[loader_spec.name]
        raise
    return module


def _fields(cls: type) -> list[tuple[str, object, object]]:
    return [(f.name, f.type, f.default) for f in dataclasses.fields(cls)]


@pytest.mark.parametrize("name", RECORDS)
def test_record_fields_match_declaration(spec: ModuleType, name: str) -> None:
    assert _fields(getattr(contract, name)) == _fields(getattr(spec, name))


@pytest.mark.parametrize("name", RECORDS)
def test_records_are_frozen_and_slotted(name: str) -> None:
    cls = getattr(contract, name)
    params = cls.__dataclass_params__
    assert params.frozen
    assert "__slots__" in cls.__dict__


@pytest.mark.parametrize("name", PROTOCOLS)
def test_protocol_methods_match_declaration(spec: ModuleType, name: str) -> None:
    ours, theirs = getattr(contract, name), getattr(spec, name)

    def methods(cls: type) -> dict[str, str]:
        return {
            member: str(inspect.signature(getattr(cls, member)))
            for member in dir(cls)
            if not member.startswith("_") and inspect.isfunction(getattr(cls, member))
        }

    assert methods(ours) == methods(theirs)
    assert methods(ours)


@pytest.mark.parametrize("name", ALIASES)
def test_type_aliases_match_declaration(spec: ModuleType, name: str) -> None:
    ours, theirs = getattr(contract, name), getattr(spec, name)
    assert typing.get_origin(ours) == typing.get_origin(theirs)

    def comparable(alias: object) -> tuple[object, ...]:
        # A union of record classes names the same records in each module.
        return tuple(arg.__name__ if isinstance(arg, type) else arg for arg in typing.get_args(alias))

    assert comparable(ours) == comparable(theirs)
    if not any(isinstance(arg, type) for arg in typing.get_args(ours)):
        assert ours == theirs


def test_contract_version() -> None:
    assert contract.CONTRACT_VERSION == "1.0"


NEW_FIELDS = [
    ("RetrievalRequest", "inspect_refused_bytes"),
    ("RetrievalResult", "inspection_prefix"),
    ("RetrievalResult", "retry_after_ms"),
    ("BrowserPage", "http_status"),
    ("BrowserPage", "retry_after_ms"),
    ("BrowserPage", "signal_headers"),
    ("Observation", "shadow_roots_undetermined"),
]


@pytest.mark.parametrize(("record", "field"), NEW_FIELDS)
def test_new_provider_fields_match_the_contract(spec: ModuleType, record: str, field: str) -> None:
    ours = {f.name: f for f in dataclasses.fields(getattr(contract, record))}
    theirs = {f.name: f for f in dataclasses.fields(getattr(spec, record))}
    assert field in ours
    assert field in theirs
    assert ours[field].default == theirs[field].default
    expected = {"shadow_roots_undetermined": False, "signal_headers": ()}.get(field)
    assert ours[field].default == expected
    assert type(ours[field].default) is type(expected)
    assert str(ours[field].type) == str(theirs[field].type)


def _page(**fields: object) -> contract.BrowserPage:
    return contract.BrowserPage("s", "p", "https://example.test/", "2026-12-08T10:00:00Z", True, **fields)  # type: ignore[arg-type]


def _result(**fields: object) -> contract.RetrievalResult:
    return contract.RetrievalResult("https://e.test/", None, "2026-12-08T10:00:00Z", 200, True, **fields)  # type: ignore[arg-type]


def test_inspect_refused_bytes_must_be_positive() -> None:
    assert contract.RetrievalRequest("https://e.test/", "default", inspect_refused_bytes=1).inspect_refused_bytes == 1
    for bad in (0, -1):
        with pytest.raises(ValueError, match="inspect_refused_bytes"):
            contract.RetrievalRequest("https://e.test/", "default", inspect_refused_bytes=bad)


def test_retry_after_ms_must_be_nonnegative() -> None:
    assert _result(retry_after_ms=0).retry_after_ms == 0
    assert _page(retry_after_ms=0).retry_after_ms == 0
    with pytest.raises(ValueError, match="retry_after_ms"):
        _result(retry_after_ms=-1)
    with pytest.raises(ValueError, match="retry_after_ms"):
        _page(retry_after_ms=-1)


def test_page_http_status_must_be_a_status_code() -> None:
    assert _page(http_status=503).http_status == 503
    for bad in (99, 600, 0):
        with pytest.raises(ValueError, match="http_status"):
            _page(http_status=bad)


def test_page_signal_headers_are_sorted_lower_case_challenge_headers() -> None:
    assert _page().signal_headers == ()
    assert _page(signal_headers=(("cf-mitigated", "challenge"),)).signal_headers == (("cf-mitigated", "challenge"),)
    both = (("cf-mitigated", "challenge"), ("x-px-blocked", "1"))
    assert _page(signal_headers=both).signal_headers == both
    assert _page(signal_headers=(("cf-mitigated", "x" * 1024),)).signal_headers[0][1] == "x" * 1024
    bad_values: list[object] = [
        (("server", "cloudflare"),),
        (("Cf-Mitigated", "challenge"),),
        (("cf-mitigated", 1),),
        (("cf-mitigated", "x" * 1025),),
        (("cf-mitigated", "a\tb"),),
        (("cf-mitigated", "a\x7f"),),
        (("cf-mitigated", "a"), ("cf-mitigated", "b")),
        ("cf-mitigated",),
        (("cf-mitigated",),),
        ((["cf-mitigated"], "challenge"),),
        ((1, "challenge"),),
    ]
    for bad in bad_values:
        with pytest.raises(ValueError, match="signal_headers"):
            _page(signal_headers=bad)


def test_inspection_prefix_is_bytes_or_none() -> None:
    assert _result(inspection_prefix=b"x").inspection_prefix == b"x"
    with pytest.raises(ValueError, match="inspection_prefix"):
        _result(inspection_prefix="x")


def test_booleans_are_not_accepted_as_integers() -> None:
    with pytest.raises(ValueError, match="inspect_refused_bytes"):
        contract.RetrievalRequest("https://e.test/", "default", inspect_refused_bytes=True)
    with pytest.raises(ValueError, match="http_status"):
        _page(http_status=True)
    with pytest.raises(ValueError, match="retry_after_ms"):
        _page(retry_after_ms=True)
    with pytest.raises(ValueError, match="retry_after_ms"):
        _result(retry_after_ms=True)
    with pytest.raises(ValueError, match="http_status"):
        contract.RetrievalResult("https://e.test/", None, "2026-12-08T10:00:00Z", True, True)


def test_page_no_store_is_a_bool() -> None:
    assert _page().no_store is False
    assert _page(no_store=True).no_store is True
    with pytest.raises(ValueError, match="no_store must be a bool"):
        _page(no_store=1)


def test_page_private_response_is_a_bool_and_private_unless_reported_otherwise() -> None:
    assert _page().private_response is True
    assert _page(private_response=False).private_response is False
    with pytest.raises(ValueError, match="private_response must be a bool"):
        _page(private_response=0)
