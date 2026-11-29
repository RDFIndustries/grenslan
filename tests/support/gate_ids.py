"""The foundation milestone gates (PRP-001 §8) that test evidence is mapped to."""

from __future__ import annotations

GATE_IDS: tuple[str, ...] = tuple(f"F-G{number:02d}" for number in range(1, 21))
