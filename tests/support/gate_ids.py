"""The milestone gates that test evidence is mapped to.

Foundation gates (PRP-001 §8) are ``F-G01`` to ``F-G20``; retrieval gates
(PRP-002 §7) are ``R-G01`` to ``R-G25``; extraction gates (PRP-003 §7) are
``E-G01`` to ``E-G08``; documents gates (PRP-004 §7) are ``D-G01`` to ``D-G08``; artifacts gates
(PRP-005 §7) are ``A-G01`` to ``A-G08``; integration gates (PRP-006 §7) are ``I-G01`` to ``I-G08``.
"""

from __future__ import annotations

FOUNDATION_GATE_IDS: tuple[str, ...] = tuple(f"F-G{number:02d}" for number in range(1, 21))
RETRIEVAL_GATE_IDS: tuple[str, ...] = tuple(f"R-G{number:02d}" for number in range(1, 26))
EXTRACTION_GATE_IDS: tuple[str, ...] = tuple(f"E-G{number:02d}" for number in range(1, 9))
DOCUMENTS_GATE_IDS: tuple[str, ...] = tuple(f"D-G{number:02d}" for number in range(1, 9))
ARTIFACTS_GATE_IDS: tuple[str, ...] = tuple(f"A-G{number:02d}" for number in range(1, 9))
INTEGRATION_GATE_IDS: tuple[str, ...] = tuple(f"I-G{number:02d}" for number in range(1, 9))
MILESTONE_GATE_IDS: dict[str, tuple[str, ...]] = {
    "foundation": FOUNDATION_GATE_IDS,
    "retrieval": RETRIEVAL_GATE_IDS,
    "extraction": EXTRACTION_GATE_IDS,
    "documents": DOCUMENTS_GATE_IDS,
    "artifacts": ARTIFACTS_GATE_IDS,
    "integration": INTEGRATION_GATE_IDS,
}
GATE_IDS: tuple[str, ...] = (
    FOUNDATION_GATE_IDS
    + RETRIEVAL_GATE_IDS
    + EXTRACTION_GATE_IDS
    + DOCUMENTS_GATE_IDS
    + ARTIFACTS_GATE_IDS
    + INTEGRATION_GATE_IDS
)
