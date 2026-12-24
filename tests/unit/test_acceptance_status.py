"""docs/implementation/ACCEPTANCE-STATUS.md records every adopted acceptance criterion exactly once."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.gate("I-G08")

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE = ROOT / "docs" / "ARCHITECTURE.md"
STATUS = ROOT / "docs" / "implementation" / "ACCEPTANCE-STATUS.md"
EVIDENCE = ROOT / "docs" / "implementation" / "evidence"
STATUSES = ("verified", "partial", "unverified")
# Criteria that stay open in v0.1, each for a condition the release notes and the ledger record:
# no host of the platform (PRP-006 §3.2), or challenges that were never met live.
CONDITIONS = {
    "T-468": ("unverified", "PRP-006 §3.2"),
    "T-469": ("unverified", "PRP-006 §3.2"),
    "T-521": ("partial", "not met live"),
}
CITED_PATH = re.compile(r"`((?:tests|docker|scripts|src|packaging|examples)/[^`\s:]+?)(?:::[^`]*)?`")
CITED_REPORT = re.compile(r"`([A-Z]+-GATES-[0-9-]+(?:-partial(?:-\d+)?)?(?:-\d+)?\.md)`")
ROW = re.compile(r"^\| (T-\d{3}) \| (.+?) \| (verified|partial|unverified|[^|]*?) \| (.*?) \| (.*?) \|$")


def criteria() -> list[tuple[str, str]]:
    found = re.findall(r"^- \[[ x]\] (T-\d{3}): (.+)$", ARCHITECTURE.read_text(encoding="utf-8"), re.M)
    return [(identifier, text.strip()) for identifier, text in found]


def rows() -> list[tuple[str, str, str, str, str]]:
    return [
        (m[1], m[2], m[3], m[4], m[5])
        for line in STATUS.read_text(encoding="utf-8").splitlines()
        if (m := ROW.match(line))
    ]


def test_every_architecture_criterion_appears_once_with_its_text() -> None:
    adopted = criteria()
    assert len(adopted) == 146
    assert [(identifier, text) for identifier, text, *_ in rows()] == adopted


def test_statuses_and_summary_agree() -> None:
    statuses = [status for _, _, status, _, _ in rows()]
    assert set(statuses) <= set(STATUSES)
    counts = {status: statuses.count(status) for status in STATUSES}
    summary = (
        f"Verified: {counts['verified']} · Partial: {counts['partial']} · Unverified: {counts['unverified']} (of 146)"
    )
    assert summary in STATUS.read_text(encoding="utf-8")
    assert sum(counts.values()) == 146


def test_partial_and_verified_rows_name_evidence() -> None:
    for identifier, _, status, evidence, remaining in rows():
        if status != "unverified":
            assert re.search(r"F-G\d\d|tests/", evidence), identifier
        if status != "verified":
            assert remaining.strip(), identifier


def test_only_recorded_conditions_remain_open() -> None:
    open_rows = {
        identifier: (status, remaining) for identifier, _, status, _, remaining in rows() if status != "verified"
    }
    assert set(open_rows) == set(CONDITIONS)
    for identifier, (status, condition) in CONDITIONS.items():
        assert open_rows[identifier][0] == status, identifier
        assert condition in open_rows[identifier][1], identifier


def test_cited_files_and_reports_exist() -> None:
    missing = []
    for identifier, _, _, evidence, remaining in rows():
        for path in CITED_PATH.findall(evidence):
            if not (ROOT / path).exists():
                missing.append((identifier, path))
        for report in CITED_REPORT.findall(evidence + remaining):
            if not (EVIDENCE / report).exists():
                missing.append((identifier, report))
    assert not missing
