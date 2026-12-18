"""The confined parser worker: what it can reach, and how each failure ends one request (gate E-G08).

Every test starts the real launcher with no network and a private root. A host
that refuses namespaces to an unprivileged user reports the tests as blocked.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from grenslan.extraction import worker
from grenslan.extraction.replies import Block, Document, Reply
from grenslan.extraction.worker import ExtractionFailed, ExtractionUnavailable, WorkerLimits, run_extraction
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

pytestmark = pytest.mark.gate("E-G08", "D-G08")  # the parse, detect and check operations share this worker

SUPPORT = Path(__file__).resolve().parents[2] / "support"
PAGES = Path(__file__).resolve().parents[2] / "unit" / "extraction" / "pages"
LIMITS = WorkerLimits(
    memory_bytes=1 << 30, cpu_seconds=10, output_bytes=1 << 20, input_bytes=1 << 22, recursion=1000, items=1000
)


class Never:
    """A cancellation that is never requested."""

    def requested(self) -> bool:
        return False

    async def wait(self) -> None:
        await asyncio.Event().wait()


class After:
    """A cancellation requested after a delay."""

    def __init__(self, seconds: float) -> None:
        self._event = asyncio.Event()
        asyncio.get_running_loop().call_later(seconds, self._event.set)

    def requested(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()


@pytest.fixture(autouse=True)
def namespaces_available() -> None:
    probe = [sys.executable, "-m", "grenslan.workers.confine", "--private-root", "--probe"]
    if subprocess.run(probe, capture_output=True, check=False).returncode == NAMESPACE_UNAVAILABLE:  # noqa: S603
        pytest.skip("BLOCKED: mount and PID namespaces unavailable here")


async def run(
    probe: str | None,
    body: bytes = b"<html></html>",
    *,
    limits: WorkerLimits = LIMITS,
    seconds: float = 20,
    cancellation: object | None = None,
    **header: object,
) -> Reply:
    return await worker._run_extraction(
        "text/html",
        None,
        body,
        limits=limits,
        deadline_monotonic=time.monotonic() + seconds,
        cancellation=cancellation or Never(),  # type: ignore[arg-type]
        host_module="extraction_hosts",
        python_path=(str(SUPPORT),),
        extra_header={"probe": probe, **header} if probe else header,
    )


def hosts_running() -> list[int]:
    """PIDs of test hosts still running anywhere on this machine."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                arguments = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if any(a == b"-m" and b == b"extraction_hosts" for a, b in itertools.pairwise(arguments)):
                found.append(int(entry.name))
    return found


@pytest.fixture
def outside() -> Iterator[Path]:
    """A directory outside /tmp holding a secret file and a listening Unix socket."""
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".grenslan-parser-probe-") as directory:
        root = Path(directory)
        (root / "secret").write_text("secret")
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(root / "service.sock"))
            listener.listen()
            yield root


async def test_golden_html_through_the_confined_worker() -> None:
    facts = await run_extraction(
        "text/html",
        None,
        (PAGES / "golden-article.html").read_bytes(),
        limits=LIMITS,
        deadline_monotonic=time.monotonic() + 30,
        cancellation=Never(),
    )
    assert isinstance(facts, Document)
    assert facts.metadata["title"] == "Measuring River Flow"
    assert facts.blocks[0] == Block("heading", "Measuring River Flow", level=1)


async def test_worker_has_no_network(outside: Path) -> None:
    facts = await run("network", sockets=[str(outside / "service.sock")])
    assert isinstance(facts, Document)
    assert facts.metadata["title"] == "ConnectionRefusedError OSError"
    assert facts.metadata["description"] == "FileNotFoundError"


async def test_worker_sees_no_service_files_or_sockets(outside: Path) -> None:
    paths: Sequence[str] = [
        str(outside / "secret"),
        str(outside / "service.sock"),
        str(Path(__file__).resolve().parents[3] / "pyproject.toml"),
        "/var/run/docker.sock",
        "/run/secrets",
        "/etc/shadow",
        str(Path.home() / ".ssh"),
    ]
    facts = await run("files", paths=list(paths))
    assert isinstance(facts, Document)
    assert facts.metadata["title"] == "[]"


@pytest.mark.gate("D-G05")
async def test_crash_is_reported() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run("crash")
    assert raised.value.code == "crashed"


@pytest.mark.gate("D-G05")
async def test_hang_times_out() -> None:
    started = time.monotonic()
    with pytest.raises(ExtractionFailed) as raised:
        await run("hang", seconds=2)
    assert raised.value.code == "timeout"
    assert time.monotonic() - started < 6
    assert hosts_running() == []


@pytest.mark.gate("D-G05")
async def test_a_crash_or_hang_ends_only_its_own_request() -> None:
    golden = (PAGES / "golden-article.html").read_bytes()
    crash, hang, normal = await asyncio.gather(
        run("crash"),
        run("hang", seconds=2),
        run_extraction(
            "text/html", None, golden, limits=LIMITS, deadline_monotonic=time.monotonic() + 30, cancellation=Never()
        ),
        return_exceptions=True,
    )
    assert isinstance(crash, ExtractionFailed)
    assert crash.code == "crashed"
    assert isinstance(hang, ExtractionFailed)
    assert hang.code == "timeout"
    assert isinstance(normal, Document)
    assert normal.metadata["title"] == "Measuring River Flow"
    assert hosts_running() == []


def _with(**changes: int) -> WorkerLimits:
    return dataclasses.replace(LIMITS, **changes)


@pytest.mark.slow
@pytest.mark.gate("D-G05")
async def test_spin_hits_the_cpu_limit() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run("spin", limits=_with(cpu_seconds=1), seconds=20)
    assert raised.value.code == "resource_limit"


@pytest.mark.slow
@pytest.mark.gate("D-G05")
async def test_memory_blow_up_is_contained() -> None:
    """The host allocates until the data-segment limit refuses it; the worker dies, the service does not."""
    with pytest.raises(ExtractionFailed) as raised:
        await run("oom", limits=_with(memory_bytes=256 << 20))
    assert raised.value.code == "crashed"
    assert hosts_running() == []


@pytest.mark.gate("D-G05")
async def test_flood_is_a_resource_limit() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run("flood", limits=_with(output_bytes=4096), flood_bytes=1 << 20)
    assert raised.value.code == "resource_limit"
    assert hosts_running() == []


@pytest.mark.gate("D-G05")
async def test_output_then_hang_times_out() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run("partial_hang", seconds=2)
    assert raised.value.code == "timeout"


async def test_malformed_reply_is_a_protocol_failure() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run("garbage")
    assert raised.value.code == "protocol"


async def test_cancellation_leaves_no_process() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run("hang", cancellation=After(1))
    assert raised.value.code == "cancelled"
    assert hosts_running() == []


@pytest.mark.gate("D-G05")
async def test_good_extraction_completes_beside_a_hanging_one() -> None:
    golden = (PAGES / "golden-article.html").read_bytes()
    hanging, good = await asyncio.gather(run("hang", seconds=4), run(None, golden), return_exceptions=True)
    assert isinstance(hanging, ExtractionFailed)
    assert isinstance(good, Document)


@pytest.mark.gate("D-G05")
async def test_oversize_input_is_refused_before_starting() -> None:
    with pytest.raises(ExtractionFailed) as raised:
        await run(None, b"x" * 2048, limits=_with(input_bytes=1024))
    assert raised.value.code == "resource_limit"


async def test_confinement_refused_raises_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "LAUNCHER", "confine_refused")
    with pytest.raises(ExtractionUnavailable):
        await run(None)


async def test_the_probe_finds_working_confinement() -> None:
    assert await worker.confinement_problem(LIMITS, time.monotonic() + 20) is None


async def test_the_probe_reports_a_host_that_cannot_confine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "LAUNCHER", "confine_refused")
    problem = await worker._confinement_problem(LIMITS, time.monotonic() + 20, python_path=(str(SUPPORT),))
    assert problem == "the parser worker could not be confined on this host"


def test_no_host_left_behind() -> None:
    assert hosts_running() == [], os.getpid()


async def test_a_worker_that_cannot_start_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*args: object, **kwargs: object) -> None:
        raise BlockingIOError(11, "Resource temporarily unavailable")

    monkeypatch.setattr("grenslan.extraction.worker.asyncio.create_subprocess_exec", refuse)
    with pytest.raises(ExtractionUnavailable, match="could not start"):
        await run_extraction(
            "text/html", None, b"<p>x</p>", limits=LIMITS, deadline_monotonic=time.monotonic() + 5, cancellation=Never()
        )


async def test_a_worker_that_writes_much_to_stderr_still_completes() -> None:
    result = await run("noisy", (PAGES / "golden-article.html").read_bytes())
    assert isinstance(result, Document)
    assert result.metadata["title"] == "Measuring River Flow"


async def test_the_worker_temporary_directories_are_small() -> None:
    result = await run("fill_tmp")
    assert isinstance(result, Document)
    assert result.metadata["title"] == "OSError OSError"


async def test_a_worker_cannot_read_another_workers_memory() -> None:
    """A non-dumpable worker's memory is closed to every process of its own user, whatever the host's Yama setting."""
    guarded = await run("sibling", undumpable=True)
    assert isinstance(guarded, Document)
    assert guarded.metadata["title"] == "PermissionError"
    # The same probe without the guard can read, so the refusal above is the guard's doing.
    exposed = await run("sibling", undumpable=False)
    assert isinstance(exposed, Document)
    assert exposed.metadata["title"] == "readable"


async def test_a_program_the_worker_executes_is_dumpable_again() -> None:
    """The flag does not survive ``execve``: a program run on content needs its own confinement, not the flag."""
    result = await run("exec_dumpable")
    assert isinstance(result, Document)
    assert result.metadata["title"] == "1"


async def test_make_undumpable_clears_the_flag_in_the_worker() -> None:
    result = await run("dumpable")
    assert isinstance(result, Document)
    assert result.metadata["title"] == "0"


@pytest.mark.skipif(not Path("/usr/bin/tesseract").exists(), reason="Tesseract is not installed on this host")
async def test_tesseract_in_the_worker_has_no_network() -> None:
    result = await run("tesseract")
    assert isinstance(result, Document)
    languages, network = result.metadata["title"], result.metadata["description"]
    assert "eng" in languages.split()
    assert network == "OSError"


async def test_temp_bytes_bounds_the_worker_tmpfs() -> None:
    result = await run("tmp_size", limits=dataclasses.replace(LIMITS, temp_bytes=4 << 20))
    assert isinstance(result, Document)
    assert result.metadata["title"] == str(4 << 20)
