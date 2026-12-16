"""Measure parser worker start-to-reply time per content family, inside the real confinement.

Every extraction starts a new confined worker, so each run pays for the
launcher, the namespaces, Python's start and the family's library imports.
The first run of a family is reported apart from the rest: it also pays for
reading those libraries from disk if they are not in the page cache. The
others are summarized by their median.

Usage: ``.venv/bin/python scripts/measure_family_workers.py [--runs 10]``
from the repository root, on a host where the parser worker can be confined.
Fixtures are built in memory with ``tests/support/binary_fixtures.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "support"))

import binary_fixtures as fixtures

from grenslan.extraction.replies import HostFailure
from grenslan.extraction.worker import Operation, WorkerLimits, run_extraction

LIMITS = WorkerLimits(
    memory_bytes=1 << 30,
    cpu_seconds=20,
    output_bytes=1 << 20,
    input_bytes=1 << 26,
    recursion=64,
    items=1000,
    pixels=100_000_000,
    expansion_bytes=1 << 28,
)


class _Never:
    """A cancellation that is never requested."""

    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


def cases() -> list[tuple[str, str, bytes, Operation]]:
    html = b"<html><head><title>T</title></head><body><article><p>" + b"Words. " * 200 + b"</p></article></body></html>"
    return [
        ("native-text (HTML parse)", "text/html", html, "parse"),
        ("pdf (3 pages)", "application/pdf", fixtures.pdf(3), "inspect"),
        ("image (PNG)", "image/png", fixtures.image("PNG", (1024, 768)), "inspect"),
        ("office (DOCX)", "application/octet-stream", fixtures.docx_file(), "inspect"),
        ("office (XLSX)", "application/octet-stream", fixtures.xlsx_file(3), "inspect"),
        ("office (PPTX)", "application/octet-stream", fixtures.pptx_file(2), "inspect"),
    ]


async def once(media_type: str, body: bytes, operation: Operation) -> float:
    started = time.perf_counter()
    reply = await run_extraction(
        media_type,
        None,
        body,
        limits=LIMITS,
        deadline_monotonic=time.monotonic() + 60,
        cancellation=_Never(),
        operation=operation,
    )
    elapsed = time.perf_counter() - started
    if isinstance(reply, HostFailure):
        raise SystemExit(f"the worker refused the fixture: {reply.code}: {reply.message}")
    return elapsed


async def main(runs: int) -> None:
    print(f"| Family | First run (ms) | Median of next {runs - 1} (ms) | Min (ms) | Max (ms) |")
    print("|---|---|---|---|---|")
    for name, media_type, body, operation in cases():
        times = [await once(media_type, body, operation) for _ in range(runs)]
        rest = [value * 1000 for value in times[1:]]
        print(f"| {name} | {times[0] * 1000:.0f} | {statistics.median(rest):.0f} | {min(rest):.0f} | {max(rest):.0f} |")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=10)
    asyncio.run(main(parser.parse_args().runs))
