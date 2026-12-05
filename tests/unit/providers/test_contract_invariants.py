"""Construction-time invariants of provider records (PC-057, PC-058)."""

from __future__ import annotations

import pytest

from grenslan.providers.contract import (
    MAX_ISSUE_MESSAGE_CHARS,
    OBSERVATION_OUTPUTS,
    ConstraintDisposition,
    Discovery,
    Issue,
    Limits,
    ProviderResult,
    RetrievalRequest,
    RetrievalResult,
    SearchRequest,
    SearchResult,
    StagedResource,
)

ISSUE = Issue("provider_unavailable", "upstream engine did not respond")
LIMIT_VALUES = {
    "max_input_bytes": 1, "max_download_bytes": 1, "max_output_bytes": 1, "max_temp_bytes": 1,
    "max_memory_bytes": 1, "max_cpu_ms": 1, "max_pixels": 1, "max_expansion_bytes": 1,
    "max_recursion": 1, "max_items": 1, "max_redirects": 0, "max_retries": 0,
}  # fmt: skip


def search_result(*items: Discovery) -> SearchResult:
    return SearchResult(items=items, constraints=(), observed_at="2026-11-27T00:00:00Z")


def test_issue_message_must_be_nonempty() -> None:
    with pytest.raises(ValueError, match="message"):
        Issue("internal_error", "")


def test_issue_message_is_bounded() -> None:
    with pytest.raises(ValueError, match="message"):
        Issue("internal_error", "x" * (MAX_ISSUE_MESSAGE_CHARS + 1))


def test_issue_code_must_be_known() -> None:
    with pytest.raises(ValueError, match="code"):
        Issue("teapot", "x")  # type: ignore[arg-type]


def test_issue_retry_after_must_be_nonnegative() -> None:
    with pytest.raises(ValueError, match="retry_after_ms"):
        Issue("rate_limited", "x", retry_after_ms=-1)


def test_completed_result_is_valid() -> None:
    assert ProviderResult("completed", search_result()).outcome == "completed"


def test_completed_no_value_result_is_permitted() -> None:
    assert ProviderResult[None]("completed", None).value is None


def test_partial_requires_value_and_issue() -> None:
    with pytest.raises(ValueError, match="issue"):
        ProviderResult("partial", search_result())
    with pytest.raises(ValueError, match="value"):
        ProviderResult("partial", None, (ISSUE,))
    assert ProviderResult("partial", search_result(), (ISSUE,)).issues == (ISSUE,)


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "timed_out", "interrupted"])
def test_unsuccessful_outcomes_require_issue(outcome: str) -> None:
    with pytest.raises(ValueError, match="issue"):
        ProviderResult(outcome, None)  # type: ignore[arg-type]
    ProviderResult(outcome, search_result(), (ISSUE,))  # type: ignore[arg-type]


def test_unknown_outcome_is_rejected() -> None:
    with pytest.raises(ValueError, match="outcome"):
        ProviderResult("accepted", None, (ISSUE,))  # type: ignore[arg-type]


def test_issues_must_be_a_tuple_of_issues() -> None:
    with pytest.raises(TypeError):
        ProviderResult("failed", None, [ISSUE])  # type: ignore[arg-type]


@pytest.mark.parametrize("field", sorted(LIMIT_VALUES))
def test_limits_reject_values_below_minimum(field: str) -> None:
    values = dict(LIMIT_VALUES)
    values[field] -= 1
    with pytest.raises(ValueError, match=field):
        Limits(**values)


def test_discovery_rank_starts_at_one() -> None:
    with pytest.raises(ValueError, match="original_rank"):
        Discovery(original_rank=0, url="https://example.org/")


def test_discovery_requires_a_locating_url() -> None:
    with pytest.raises(ValueError, match="url"):
        Discovery(original_rank=1, title="no address")
    Discovery(original_rank=1, url="https://example.org/")
    Discovery(original_rank=1, image_url="https://example.org/a.png")
    Discovery(original_rank=1, source_page_url="https://example.org/page")


def test_discovery_category_metadata_names_are_unique() -> None:
    with pytest.raises(ValueError, match="category_metadata"):
        Discovery(original_rank=1, url="https://example.org/", category_metadata=(("doi", "a"), ("doi", "b")))


def test_search_request_bounds() -> None:
    with pytest.raises(ValueError, match="query"):
        SearchRequest(query="", category="general", max_results=10)
    with pytest.raises(ValueError, match="max_results"):
        SearchRequest(query="q", category="general", max_results=0)


def test_constraint_disposition_status_is_checked() -> None:
    with pytest.raises(ValueError, match="status"):
        ConstraintDisposition("language", "ignored")  # type: ignore[arg-type]


def test_search_result_items_must_be_discoveries() -> None:
    with pytest.raises(TypeError):
        SearchResult(items=({"url": "x"},), constraints=(), observed_at="2026-11-27T00:00:00Z")  # type: ignore[arg-type]


def _retrieval(**overrides: object) -> RetrievalResult:
    fields: dict[str, object] = {
        "requested_url": "https://example.org/a",
        "final_url": "https://example.org/a",
        "observed_at": "2026-11-29T12:00:00.000Z",
        "http_status": 200,
        "complete": True,
    }
    fields.update(overrides)
    return RetrievalResult(**fields)  # type: ignore[arg-type]


def test_retrieval_request_requires_a_url_and_known_freshness() -> None:
    RetrievalRequest(url="https://example.org/", freshness="default")
    with pytest.raises(ValueError, match="url"):
        RetrievalRequest(url="", freshness="default")
    with pytest.raises(ValueError, match="freshness"):
        RetrievalRequest(url="https://example.org/", freshness="sometimes")  # type: ignore[arg-type]


def test_an_incomplete_retrieval_carries_no_original() -> None:
    original = StagedResource(handle="h", media_type="text/html", size_bytes=1, sha256="0" * 64)
    _retrieval(original=original)
    with pytest.raises(ValueError, match="complete"):
        _retrieval(complete=False, original=original)


def test_not_modified_carries_no_new_original() -> None:
    _retrieval(http_status=304, not_modified=True)
    original = StagedResource(handle="h", media_type="text/html", size_bytes=1, sha256="0" * 64)
    with pytest.raises(ValueError, match="not_modified"):
        _retrieval(http_status=304, not_modified=True, original=original)


def test_retrieval_result_fields_are_checked() -> None:
    with pytest.raises(TypeError, match="redirects"):
        _retrieval(redirects=["https://example.org/b"])
    with pytest.raises(TypeError, match="retrieval_conditions"):
        _retrieval(retrieval_conditions=["x"])
    with pytest.raises(ValueError, match="safe_metadata"):
        _retrieval(safe_metadata=(("route", "http"), ("route", "http")))
    with pytest.raises(ValueError, match="http_status"):
        _retrieval(http_status=99)
    with pytest.raises(ValueError, match="observed_at"):
        _retrieval(observed_at="")


def test_an_issue_s_outputs_must_be_a_tuple_of_strings() -> None:
    with pytest.raises(TypeError):
        Issue("resource_limit", "m", outputs=["dom"])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Issue("resource_limit", "m", outputs=(1,))  # type: ignore[arg-type]


def test_an_issue_names_each_output_at_most_once() -> None:
    with pytest.raises(ValueError, match="at most once"):
        Issue("resource_limit", "m", outputs=("dom", "dom"))


def test_an_issue_without_outputs_names_none() -> None:
    assert Issue("timeout", "m").outputs == ()


def test_the_observation_outputs_are_the_include_values() -> None:
    assert frozenset({"text", "headings", "links", "elements", "dom", "screenshot"}) == OBSERVATION_OUTPUTS
