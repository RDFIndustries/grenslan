"""docs/implementation/ACCEPTANCE-STATUS.md records every adopted acceptance criterion exactly once."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE = ROOT / "docs" / "ARCHITECTURE.md"
STATUS = ROOT / "docs" / "implementation" / "ACCEPTANCE-STATUS.md"
STATUSES = ("verified", "partial", "unverified")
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
    assert len(adopted) == 124
    assert [(identifier, text) for identifier, text, *_ in rows()] == adopted


def test_statuses_and_summary_agree() -> None:
    statuses = [status for _, _, status, _, _ in rows()]
    assert set(statuses) <= set(STATUSES)
    counts = {status: statuses.count(status) for status in STATUSES}
    summary = (
        f"Verified: {counts['verified']} · Partial (foundation portion): {counts['partial']} · "
        f"Unverified: {counts['unverified']} (of 124)"
    )
    assert summary in STATUS.read_text(encoding="utf-8")
    assert sum(counts.values()) == 124


def test_partial_and_verified_rows_name_evidence() -> None:
    for identifier, _, status, evidence, remaining in rows():
        if status != "unverified":
            assert re.search(r"F-G\d\d|tests/", evidence), identifier
        if status != "verified":
            assert remaining.strip(), identifier
