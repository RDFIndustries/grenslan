"""Run one extraction in a confined, short-lived parser worker and return its checked reply (AD-403, AD-437).

Each call starts ``python -I -m grenslan.extraction.host`` under
``grenslan.workers.confine`` with:

- no network: loopback only and no relay, so nothing the parser does can
  leave the host;
- a private read-only root holding only the system libraries, the Python
  environment and this package, ``ld.so.cache`` and ``localtime``, with
  private in-memory ``/tmp`` and ``/dev/shm``; no service file, secret,
  socket or other worker's data is in it;
- a data-segment limit (``memory_bytes``) and a CPU-time limit
  (``cpu_seconds``), inherited from the launcher.

The capture goes in on standard input and one reply comes back on standard
output. The service reads at most ``output_bytes`` of it. It kills the
launcher's process group (the PID namespace's init is in it, and the kernel
kills every process in the namespace when the init dies) at the deadline, on
cancellation and on oversized output, and always waits for it before
returning. Nothing is parsed in the service process: if the launcher cannot
confine the worker (status 70), ``ExtractionUnavailable`` is raised and there
is no fallback. Every other failure ends this one request as
``ExtractionFailed``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import grenslan
from grenslan.extraction.protocol import ProtocolViolation, encode_request
from grenslan.extraction.replies import Reply, parse_frame
from grenslan.providers.contract import Cancellation
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

LAUNCHER = "grenslan.workers.confine"
HOST = "grenslan.extraction.host"
# Status of a command the kernel stopped for exceeding its CPU-time limit (128 + SIGXCPU), or killed after it.
_CPU_EXCEEDED = (128 + signal.SIGXCPU, 128 + signal.SIGKILL)
# The worker's /tmp and /dev/shm replace the launcher's larger defaults: the
# parser writes nothing there, and their memory is outside the data limit.
TEMP_BYTES = 1 << 20
_DRAIN_BYTES = 1 << 16
_READ_BYTES = 65536

type FailureCode = Literal["timeout", "cancelled", "resource_limit", "crashed", "protocol"]
type Operation = Literal["parse", "inspect", "detect", "render", "media", "check", "ocr", "transform"]


@dataclass(frozen=True, slots=True)
class WorkerLimits:
    """The bounds of one extraction, from the content provider instance's limits."""

    memory_bytes: int
    cpu_seconds: int
    output_bytes: int
    input_bytes: int
    recursion: int
    items: int
    temp_bytes: int = TEMP_BYTES
    """The size of the worker's private ``/tmp`` and ``/dev/shm``, each."""
    pixels: int | None = None
    """The most pixels an image may claim before it is refused undecoded."""
    expansion_bytes: int | None = None
    """The most bytes an archive may expand to."""


class ExtractionUnavailable(Exception):
    """The parser worker could not be confined on this host; nothing was parsed."""


class ExtractionFailed(Exception):
    """One extraction ended without a usable reply."""

    def __init__(self, code: FailureCode, message: str) -> None:
        super().__init__(message)
        self.code: FailureCode = code


def confinement_arguments(
    limits: WorkerLimits, python_path: Sequence[str] = (), read_only_data: Sequence[str] = ()
) -> list[str]:
    """The launcher's options for a parser worker, everything before ``--``; ``read_only_data`` are further
    directories bound read-only, such as a profile's model files. The private ``/tmp`` and ``/dev/shm`` are
    ``limits.temp_bytes`` each."""
    read_only = ["/usr"]
    read_only += [path for path in ("/lib", "/lib64") if os.path.isdir(path) and not os.path.islink(path)]
    read_only.append(sys.prefix)
    if not Path(sys.base_prefix).is_relative_to("/usr"):
        read_only.append(sys.base_prefix)
    package = Path(grenslan.__file__).parent
    if not any(package.is_relative_to(path) for path in read_only):
        read_only.append(str(package))
    read_only += [path for path in python_path if path not in read_only]
    read_only += [path for path in read_only_data if path not in read_only]
    arguments = [
        "--private-root",
        "--rlimit-data",
        str(limits.memory_bytes),
        "--rlimit-cpu",
        str(limits.cpu_seconds),
        "--etc",
        "ld.so.cache",
        "--etc",
        "localtime",
        "--tmpfs",
        f"/tmp:{limits.temp_bytes}",  # noqa: S108 - the worker's private, size-bounded tmpfs
        "--tmpfs",
        f"/dev/shm:{limits.temp_bytes}",  # noqa: S108 - likewise
    ]
    for path in read_only:
        arguments += ["--bind-ro", path]
    return arguments


async def _drain(stream: asyncio.StreamReader) -> None:
    """Read and discard the worker's diagnostics, so a full pipe never stalls it."""
    while await stream.read(_DRAIN_BYTES):
        pass


def _environment(python_path: Sequence[str]) -> dict[str, str]:
    environment = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": "/nonexistent",
        "TMPDIR": "/tmp",  # noqa: S108 - the worker's own private in-memory /tmp
        "PYTHONDONTWRITEBYTECODE": "1",
        # A worker answers one request on one thread. A numeric library a parser imports (openpyxl imports numpy
        # when it is installed) would otherwise size a thread pool to the host's cores, and its buffers alone can
        # pass the worker's data limit.
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
    }
    if python_path:
        environment["PYTHONPATH"] = os.pathsep.join(python_path)
    return environment


def _kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


async def _read_bounded(stream: asyncio.StreamReader, limit: int) -> bytes | None:
    """Everything on the stream, or None once it passes ``limit`` bytes."""
    chunks: list[bytes] = []
    size = 0
    while chunk := await stream.read(_READ_BYTES):
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _feed(stdin: asyncio.StreamWriter, request: bytes) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stdin.write(request)
        await stdin.drain()
    stdin.close()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        await stdin.wait_closed()


async def confinement_problem(limits: WorkerLimits, deadline_monotonic: float) -> str | None:
    """Why a parser worker cannot be confined on this host, or ``None`` if it can.

    The launcher sets up the worker's private root, binds and limits as for an
    extraction, then exits without running anything.
    """
    return await _confinement_problem(limits, deadline_monotonic)


async def _confinement_problem(
    limits: WorkerLimits, deadline_monotonic: float, python_path: Sequence[str] = ()
) -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            *_launcher(python_path),
            *confinement_arguments(limits, python_path),
            "--probe",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=_environment(python_path),
            cwd="/",
            start_new_session=True,
        )
    except OSError as error:
        return f"the parser worker could not start ({type(error).__name__})"
    try:
        status = await asyncio.wait_for(process.wait(), timeout=max(0.0, deadline_monotonic - time.monotonic()))
    except TimeoutError:
        return "the confinement probe did not finish before the deadline"
    finally:
        _kill(process)
        await process.wait()
    if status == NAMESPACE_UNAVAILABLE:
        return "the parser worker could not be confined on this host"
    if status != 0:
        return f"the confinement probe failed with status {status}"
    return None


def _launcher(python_path: Sequence[str]) -> list[str]:
    return [sys.executable, "-m", LAUNCHER] if python_path else [sys.executable, "-I", "-m", LAUNCHER]


async def run_extraction(
    media_type: str,
    format: str | None,
    body: bytes,
    *,
    limits: WorkerLimits,
    deadline_monotonic: float,
    cancellation: Cancellation,
    operation: Operation = "parse",
    selection: Mapping[str, object] | None = None,
    pages: Sequence[int] | None = None,
    method: str | None = None,
    fields: Mapping[str, object] | None = None,
) -> Reply:
    """Process ``body`` in a new confined worker; raises ``ExtractionFailed`` or ``ExtractionUnavailable``.

    The worker detects the format from the content and the declared ``media_type``; a ``format`` is parsed as
    that format if the content is valid in it. ``parse`` returns the document, ``inspect`` what the worker
    found without extracting, ``detect`` only which adopted format the content is; ``selection`` limits the
    work to pages, a region, a sheet, a slide or a frame. A PDF ``parse`` reads only ``pages`` (one-based), by
    ``method``. ``render`` and ``check`` take their own request ``fields``: the dpi, format, region and pixel
    bounds of a render, the sizes and claimed media types of the images a check reads from ``body``.
    """
    extra: dict[str, object] = {**(fields or {}), "operation": operation}
    if selection is not None:
        extra["selection"] = dict(selection)
    if pages is not None:
        extra["pages"] = list(pages)
    if method is not None:
        extra["method"] = method
    return await _run_extraction(
        media_type,
        format,
        body,
        limits=limits,
        deadline_monotonic=deadline_monotonic,
        cancellation=cancellation,
        extra_header=extra,
    )


async def _run_extraction(
    media_type: str,
    format: str | None,
    body: bytes,
    *,
    limits: WorkerLimits,
    deadline_monotonic: float,
    cancellation: Cancellation,
    host_module: str = HOST,
    python_path: Sequence[str] = (),
    extra_header: Mapping[str, object] | None = None,
) -> Reply:
    """``run_extraction``, with the host module, import path and extra request fields that tests use to run
    deliberately broken hosts through the same confinement."""
    if len(body) > limits.input_bytes:
        raise ExtractionFailed("resource_limit", f"the content is larger than {limits.input_bytes} bytes")
    if cancellation.requested():
        raise ExtractionFailed("cancelled", "the request was cancelled")
    if deadline_monotonic <= time.monotonic():
        raise ExtractionFailed("timeout", "the deadline passed before extraction started")
    header: dict[str, object] = {
        **(extra_header or {}),
        "media_type": media_type,
        "max_items": limits.items,
        "max_recursion": limits.recursion,
        "max_output": limits.output_bytes,
    }
    if limits.pixels is not None:
        header["max_pixels"] = limits.pixels
    if limits.expansion_bytes is not None:
        header["max_expansion"] = limits.expansion_bytes
    if format is not None:
        header["format"] = format
    interpreter = [sys.executable, "-m", host_module] if python_path else [sys.executable, "-I", "-m", host_module]
    try:
        process = await asyncio.create_subprocess_exec(
            *_launcher(python_path),
            *confinement_arguments(limits, python_path),
            "--",
            *interpreter,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_environment(python_path),
            cwd="/",
            start_new_session=True,
        )
    except OSError as error:
        raise ExtractionUnavailable(f"the parser worker could not start ({type(error).__name__})") from error
    # Requested as pipes above.
    assert process.stdin is not None  # noqa: S101
    assert process.stdout is not None  # noqa: S101
    assert process.stderr is not None  # noqa: S101
    feeding = asyncio.create_task(_feed(process.stdin, encode_request(header, body)))
    reading = asyncio.create_task(_read_bounded(process.stdout, limits.output_bytes))
    errors = asyncio.create_task(_drain(process.stderr))
    cancelled = asyncio.create_task(cancellation.wait())
    try:
        done, _ = await asyncio.wait(
            {reading, cancelled}, timeout=max(0.0, deadline_monotonic - time.monotonic()), return_when="FIRST_COMPLETED"
        )
        if cancelled in done:
            raise ExtractionFailed("cancelled", "the request was cancelled")
        if reading not in done:
            raise ExtractionFailed("timeout", "the parser did not finish before the deadline")
        output = reading.result()
        if output is None:
            raise ExtractionFailed("resource_limit", f"the parser's output exceeded {limits.output_bytes} bytes")
        remaining = max(0.0, deadline_monotonic - time.monotonic())
        try:
            status = await asyncio.wait_for(process.wait(), timeout=remaining)
        except TimeoutError as error:
            raise ExtractionFailed("timeout", "the parser did not exit before the deadline") from error
    finally:
        _kill(process)
        for task in (feeding, reading, errors, cancelled):
            task.cancel()
        await asyncio.gather(feeding, reading, errors, cancelled, return_exceptions=True)
        await process.wait()
    if status == NAMESPACE_UNAVAILABLE:
        raise ExtractionUnavailable("the parser worker could not be confined on this host")
    if status in _CPU_EXCEEDED and not output:
        raise ExtractionFailed("resource_limit", "the parser exceeded its CPU-time limit")
    if status != 0:
        raise ExtractionFailed("crashed", f"the parser exited with status {status}")
    try:
        return parse_frame(output, max_items=limits.items)
    except ProtocolViolation as error:
        raise ExtractionFailed("protocol", f"the parser's reply was refused: {error}") from error
