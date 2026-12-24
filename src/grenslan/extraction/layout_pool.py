"""The service's side of the ``layout`` profile: one confined Docling template per instance (``layout_server``).

The template is started lazily, on the first conversion, under ``grenslan.workers.confine`` with the parser
worker's confinement (no network, a private read-only root, the models directory bound read-only, private
``/tmp`` of ``temp_bytes``). The service holds the other end of its control channel. For each conversion it makes
two pipes, passes the child's ends with the fork request, writes the request frame to one and reads at most
``output_bytes`` of reply from the other. A conversion that outlives its deadline or is canceled has its child
killed; nothing is parsed in the service.

The template loads under its own start limit, ``TEMPLATE_START_SECONDS``, not the deadline of the request that
started it: a request whose deadline passes first fails as ``ExtractionUnavailable`` (retryable), and the template
keeps loading for the requests after it. A template that dies fails the conversions in flight as
``ExtractionUnavailable`` and is started again by the next conversion, after a delay that starts at one second and
doubles to sixty while it keeps failing; so is a template that cannot be told to end a child. With a GPU
``device`` the template converts in place, one conversion at a time, under the conversion's CPU limit, and is
replaced before serving another owner context, after ``recycle_after`` conversions, after ``idle_timeout_ms``
without one, and after any failure, deadline or cancellation, which ends it at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import signal
import socket
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from grenslan.extraction.protocol import encode_request
from grenslan.extraction.worker import (
    _CPU_EXCEEDED,
    ExtractionFailed,
    ExtractionUnavailable,
    WorkerLimits,
    _drain,
    _environment,
    _launcher,
    confinement_arguments,
)
from grenslan.providers.contract import Cancellation
from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

TEMPLATE = "grenslan.extraction.layout_server"
DEFAULT_MODELS_PATH = "/opt/grenslan/models"
# The template's own CPU time over its life: loading the models and forking. Children start their count at zero.
TEMPLATE_CPU_SECONDS = 3600
# How long the template may take to load the models, whatever the deadline of the request that started it.
TEMPLATE_START_SECONDS = 300
_LOGGER = logging.getLogger(__name__)
_MESSAGE_BYTES = 4096
# One thread for every math library: OpenBLAS otherwise reserves buffers for every CPU, past the data limit, and a
# template that has started no thread pool is safe to fork. Nothing may be downloaded.
TEMPLATE_ENVIRONMENT = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
}
_READ_BYTES = 65536
DEVICES = ("cpu", "cuda", "xpu", "auto")
LAYOUT_SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "device": {"enum": list(DEVICES)},
        "recycle_after": {"type": "integer", "minimum": 1, "maximum": 1_000_000},
        "idle_timeout_ms": {"type": "integer", "minimum": 1000, "maximum": 86_400_000},
        "models_path": {"type": "string", "pattern": "^/[^\\x00]{0,4095}$"},
    },
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class LayoutSettings:
    """How an instance runs Docling: on which device, where the models are, and when a GPU worker is replaced."""

    device: str = "cpu"
    recycle_after: int = 100
    idle_timeout_ms: int = 600_000
    models_path: str = DEFAULT_MODELS_PATH


def layout_settings(adapter_settings: Mapping[str, Any]) -> LayoutSettings:
    """The settings from an instance's ``adapter_settings``, already checked against ``LAYOUT_SETTINGS_SCHEMA``."""
    return LayoutSettings(**{key: adapter_settings[key] for key in LayoutSettings.__slots__ if key in adapter_settings})


class _Template:
    def __init__(self, process: asyncio.subprocess.Process, control: socket.socket, pid: int) -> None:
        self.process = process
        self.control = control
        self.pid = pid
        self.exits: dict[int, asyncio.Future[int]] = {}
        self.served = 0
        self.owner: str | None = None
        self.last_used = time.monotonic()
        self.listener: asyncio.Task[None] | None = None
        self.errors: asyncio.Task[None] | None = None
        self.retired = False
        """Ended on purpose, so its end is not a failure that delays the next start."""

    @property
    def alive(self) -> bool:
        return self.process.returncode is None and self.listener is not None and not self.listener.done()


class LayoutPool:
    def __init__(
        self,
        settings: LayoutSettings,
        limits: WorkerLimits,
        *,
        template_module: str = TEMPLATE,
        python_path: Sequence[str] = (),
        first_backoff: float = 1.0,
        max_backoff: float = 60.0,
        languages: Sequence[str] = (),
        tessdata: str | None = None,
    ) -> None:
        """``languages`` and ``tessdata`` configure Tesseract for regions with no text of the PDF's own; without
        them such regions are left unread."""
        self._settings = settings
        self._recognition = {"languages": list(languages), "tessdata": tessdata} if languages and tessdata else {}
        self._limits = limits
        self._module = template_module
        self._python_path = tuple(python_path)
        self._first_backoff = first_backoff
        self._max_backoff = max_backoff
        self._backoff = 0.0
        self._not_before = 0.0
        self._template: _Template | None = None
        self._start_task: asyncio.Task[_Template] | None = None
        self._ending: set[asyncio.Task[None]] = set()
        self._starting = asyncio.Lock()
        self._in_place = asyncio.Lock()
        self._numbers = itertools.count(1)

    @property
    def gpu(self) -> bool:
        return self._settings.device != "cpu"

    @property
    def template_pid(self) -> int | None:
        """The template's process ID inside its namespace, as it reported it; None when none is running."""
        template = self._template
        return template.pid if template is not None and template.alive else None

    async def convert(
        self,
        body: bytes,
        header: Mapping[str, object],
        *,
        deadline_monotonic: float,
        cancellation: Cancellation,
        owner: str = "",
        limits: WorkerLimits | None = None,
    ) -> bytes:
        """The raw reply frame for one conversion; raises ``ExtractionFailed`` or ``ExtractionUnavailable``.

        ``limits`` bound this conversion's child (memory, CPU and reply size), within the pool's own."""
        bounds = self._limits if limits is None else limits
        if not self.gpu:
            warm = self.template_pid is not None
            template = await self._ready(deadline_monotonic)
            try:
                return await self._converted(template, body, header, deadline_monotonic, cancellation, bounds)
            except ExtractionFailed as error:
                if error.code == "timeout" and not warm:
                    # The request spent its time waiting for the template, so the timeout is not the pages'.
                    raise ExtractionUnavailable(
                        "the layout worker started during this request, which then ran out of time"
                    ) from error
                raise
        async with self._in_place:
            template = await self._ready(deadline_monotonic)
            if self._stale(template, owner):
                await self._stop(template)
                template = await self._ready(deadline_monotonic)
            template.owner = owner
            try:
                return await self._converted(template, body, header, deadline_monotonic, cancellation, bounds)
            except BaseException:
                # The template converts in place, so a failed, ended or canceled conversion ends it; this is
                # shielded so that a second cancellation cannot leave it running.
                await asyncio.shield(self._stop(template))
                raise
            finally:
                template.served += 1
                template.last_used = time.monotonic()

    def _stale(self, template: _Template, owner: str) -> bool:
        idle = (time.monotonic() - template.last_used) * 1000 > self._settings.idle_timeout_ms
        changed = template.owner is not None and template.owner != owner
        return changed or idle or template.served >= self._settings.recycle_after

    async def close(self) -> None:
        if self._start_task is not None:
            self._start_task.cancel()
            with contextlib.suppress(BaseException):
                await self._start_task
        if self._template is not None:
            await self._stop(self._template)
        if self._ending:
            await asyncio.gather(*self._ending, return_exceptions=True)

    async def _ready(self, deadline_monotonic: float) -> _Template:
        async with self._starting:
            template = self._template
            if template is not None and template.alive:
                return template
            if template is not None:
                await self._stop(template)
            if self._start_task is None:
                wait = self._not_before - time.monotonic()
                if wait > 0:
                    if time.monotonic() + wait > deadline_monotonic:
                        raise ExtractionUnavailable("the layout worker is restarting after a failure")
                    await asyncio.sleep(wait)
                self._start_task = asyncio.create_task(self._launch())
                self._start_task.add_done_callback(_retrieved)
            starting = self._start_task
        # Waiting is shielded: a request that gives up leaves the start running for the next one.
        done, _ = await asyncio.wait({starting}, timeout=max(0.0, deadline_monotonic - time.monotonic()))
        if starting not in done:
            raise ExtractionUnavailable("the layout worker is still starting; it will serve a later request")
        return starting.result()

    async def _launch(self) -> _Template:
        try:
            template = await self._start(time.monotonic() + TEMPLATE_START_SECONDS)
        except ExtractionUnavailable:
            self._failed()
            raise
        finally:
            self._start_task = None
        self._template = template
        self._backoff = 0.0
        return template

    def _failed(self) -> None:
        self._backoff = self._first_backoff if self._backoff == 0 else min(self._backoff * 2, self._max_backoff)
        self._not_before = time.monotonic() + self._backoff

    async def _start(self, deadline_monotonic: float) -> _Template:
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        limits = replace(self._limits, cpu_seconds=TEMPLATE_CPU_SECONDS)
        interpreter = [sys.executable, "-I", "-m", self._module]
        if self._python_path:
            interpreter = [sys.executable, "-m", self._module]
        try:
            process = await asyncio.create_subprocess_exec(
                *_launcher(self._python_path),
                *confinement_arguments(limits, self._python_path, [self._settings.models_path]),
                "--",
                *interpreter,
                stdin=theirs.fileno(),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env={**_environment(self._python_path), **TEMPLATE_ENVIRONMENT},
                cwd="/",
                start_new_session=True,
            )
        except OSError as error:
            ours.close()
            raise ExtractionUnavailable(f"the layout worker could not start ({type(error).__name__})") from error
        finally:
            theirs.close()
        ours.setblocking(False)
        assert process.stderr is not None  # noqa: S101 - requested as a pipe above
        errors = asyncio.create_task(_drain(process.stderr))
        loop = asyncio.get_running_loop()
        config = {"models_path": self._settings.models_path, "device": self._settings.device, **self._recognition}
        try:
            await loop.sock_sendall(ours, json.dumps(config).encode())
            remaining = max(0.0, deadline_monotonic - time.monotonic())
            first = await asyncio.wait_for(loop.sock_recv(ours, _MESSAGE_BYTES), timeout=remaining)
        except (TimeoutError, OSError) as error:
            await _end(process, ours, errors)
            raise ExtractionUnavailable("the layout worker did not become ready before the deadline") from error
        if not first:
            status = await _end(process, ours, errors)
            if status == NAMESPACE_UNAVAILABLE:
                raise ExtractionUnavailable("the layout worker could not be confined on this host")
            raise ExtractionUnavailable(f"the layout worker ended as it started (status {status})")
        message = json.loads(first)
        if message.get("status") != "ready":
            await _end(process, ours, errors)
            raise ExtractionUnavailable(str(message.get("message", "the layout worker is unavailable"))[:1000])
        template = _Template(process, ours, int(message.get("pid", 0)))
        template.errors = errors
        template.listener = asyncio.create_task(self._listen(template))
        return template

    async def _listen(self, template: _Template) -> None:
        """Deliver each child's exit status; when the channel closes, fail every conversion still waiting."""
        loop = asyncio.get_running_loop()
        try:
            while message := await loop.sock_recv(template.control, _MESSAGE_BYTES):
                notice = json.loads(message)
                waiting = template.exits.pop(int(notice.get("id", -1)), None)
                if waiting is not None and not waiting.done():
                    waiting.set_result(int(notice.get("exit", 1)))
        except OSError, ValueError:
            pass
        finally:
            for waiting in template.exits.values():
                if not waiting.done():
                    waiting.set_exception(ExtractionUnavailable("the layout worker ended during the conversion"))
            # Ending the launcher's group ends the namespace, and with it every child still converting.
            if template.process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(template.process.pid, signal.SIGKILL)
            if self._template is template and not template.retired:
                self._failed()

    async def _stop(self, template: _Template) -> None:
        template.retired = True
        if self._template is template:
            self._template = None
        if template.listener is not None:
            template.listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await template.listener
        await _end(template.process, template.control, template.errors)

    async def _converted(
        self,
        template: _Template,
        body: bytes,
        header: Mapping[str, object],
        deadline_monotonic: float,
        cancellation: Cancellation,
        limits: WorkerLimits,
    ) -> bytes:
        number = next(self._numbers)
        exit_status: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        template.exits[number] = exit_status
        request_read, request_write = os.pipe()
        reply_read, reply_write = os.pipe()
        try:
            socket.send_fds(template.control, [json.dumps({"id": number}).encode()], [request_read, reply_write])
        except OSError as error:
            for descriptor in (request_write, reply_read):
                os.close(descriptor)
            template.exits.pop(number, None)
            raise ExtractionUnavailable("the layout worker is not accepting conversions") from error
        finally:
            os.close(request_read)
            os.close(reply_write)
        frame = encode_request(
            {
                **header,
                "memory_bytes": min(limits.memory_bytes, self._limits.memory_bytes),
                "cpu_seconds": limits.cpu_seconds,
                "max_output": limits.output_bytes,
            },
            body,
        )
        feeding = asyncio.create_task(asyncio.to_thread(_write_all, request_write, frame))
        reading = asyncio.create_task(asyncio.to_thread(_read_bounded, reply_read, limits.output_bytes))
        canceled = asyncio.create_task(cancellation.wait())
        answered = False
        try:
            waiting: set[asyncio.Future[Any]] = {reading, canceled, exit_status}
            done, _ = await asyncio.wait(
                waiting,
                timeout=max(0.0, deadline_monotonic - time.monotonic()),
                return_when="FIRST_COMPLETED",
            )
            if canceled in done:
                raise ExtractionFailed("cancelled", "the request was cancelled")
            if not done:
                raise ExtractionFailed("timeout", "the layout conversion did not finish before the deadline")
            if exit_status in done and reading not in done:
                # The child is gone; its reply, if any, is already in the pipe.
                read, _ = await asyncio.wait({reading}, timeout=max(0.0, deadline_monotonic - time.monotonic()))
                if reading not in read:
                    raise ExtractionFailed("timeout", "the layout conversion did not finish before the deadline")
            output = reading.result()
            if output is None:
                raise ExtractionFailed(
                    "resource_limit", f"the layout conversion's output exceeded {limits.output_bytes} bytes"
                )
            if output:
                answered = True
                return output
            status = await asyncio.wait_for(exit_status, timeout=max(0.0, deadline_monotonic - time.monotonic()))
            if status < 0 and 128 - status in _CPU_EXCEEDED:
                raise ExtractionFailed("resource_limit", "the layout conversion exceeded its CPU or memory limit")
            raise ExtractionFailed("crashed", f"the layout conversion ended without a reply (status {status})")
        except TimeoutError as error:
            raise ExtractionFailed("timeout", "the layout conversion did not finish before the deadline") from error
        finally:
            canceled.cancel()
            if not exit_status.done():
                # A conversion that answered is ending by itself; in place, its template is still wanted.
                if not (answered and self.gpu):
                    self._end_conversion(template, number)
                exit_status.cancel()
            template.exits.pop(number, None)
            # Both threads end once the child is gone: its death closes the far end of each pipe. The writer
            # closes the request pipe itself; the reply pipe is closed after its reader has finished, by a task
            # of its own, so that a cancellation repeated at every await cannot skip it.
            ending = asyncio.create_task(_settle(feeding, reading, reply_read))
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)
            await asyncio.shield(ending)

    def _end_conversion(self, template: _Template, number: int) -> None:
        """End a conversion that is still running: its child, or in place the template itself."""
        if not self.gpu:
            # The template kills only a child it has not yet reaped, so the number cannot name another process.
            try:
                template.control.send(json.dumps({"kill": number}).encode())
                return
            except OSError as error:
                _LOGGER.warning("the layout worker could not be told to end a conversion (%s)", type(error).__name__)
        # In place, or when the template cannot be told: ending the launcher's group ends every conversion.
        template.retired = self.gpu
        if template.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(template.process.pid, signal.SIGKILL)


def _retrieved(task: asyncio.Task[Any]) -> None:
    """Mark a start's failure as seen: the requests that waited for it have each been told."""
    if not task.cancelled():
        task.exception()


async def _settle(feeding: asyncio.Task[None], reading: asyncio.Task[bytes | None], reply_read: int) -> None:
    try:
        with contextlib.suppress(Exception):
            await feeding
        with contextlib.suppress(Exception):
            await reading
    finally:
        os.close(reply_read)


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    with contextlib.suppress(BrokenPipeError, OSError):
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
    with contextlib.suppress(OSError):
        os.close(descriptor)


def _read_bounded(descriptor: int, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    size = 0
    while chunk := os.read(descriptor, _READ_BYTES):
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _end(process: asyncio.subprocess.Process, control: socket.socket, errors: asyncio.Task[None] | None) -> int:
    control.close()
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    status = await process.wait()
    if errors is not None:
        with contextlib.suppress(Exception):
            await errors
    return status
