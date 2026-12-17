"""The ``layout`` profile's template: load Docling once, then fork one child per conversion (PRP-004 D03).

Run as ``python -I -m grenslan.extraction.layout_server`` inside ``grenslan.workers.confine``, like the parser
worker, with the models directory bound read-only. Its standard input is its control channel, one end of a Unix
``SOCK_SEQPACKET`` pair the service holds; it has no other socket. The first message configures it::

    {"models_path": "...", "device": "cpu", "languages": ["eng"], "tessdata": "..."}

It checks every model file against its pinned digest (``layout_models.verify``), loads the converter, and answers
``{"status": "ready"}``, or ``{"status": "unavailable", "message": ...}`` and exits. Then, on CPU, each control
message ``{"id": N}`` carries two pipe descriptors (``SCM_RIGHTS``): the child's request pipe and its reply pipe.
The template forks a child for it and goes back to waiting; it never converts. The child closes the control
channel, lowers its limits to the request's (``memory_bytes`` as the data-segment limit, ``cpu_seconds``), makes
itself non-dumpable, reads one request frame, converts, writes one reply frame and exits. Request bodies and
replies never cross the control channel: it carries fork requests one way and ``{"id": N, "exit": STATUS}`` for
each child the other. ``{"kill": N}`` ends child N.

On a GPU (``device`` other than ``cpu``) a device cannot be shared with forked children, so the template converts
each request itself, one at a time; the service recycles it per owner (``layout_pool``).
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import resource
import selectors
import signal
import socket
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, Unsupported
from grenslan.extraction.host import CONFINEMENT_UNAVAILABLE, MAX_BODY_BYTES, MAX_HEADER_BYTES, make_undumpable
from grenslan.extraction.protocol import PROTOCOL_VERSION, ProtocolViolation, decode_request, encode_reply

MAX_MESSAGE_BYTES = 4096
_POLL_SECONDS = 0.2


class Converter(Protocol):
    def convert(self, header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]: ...


type Loader = Callable[[dict[str, Any]], Converter]


def _failure(code: str, message: str) -> dict[str, object]:
    return {"protocol": PROTOCOL_VERSION, "status": "error", "code": code, "message": message}


def _send(control: socket.socket, message: dict[str, object]) -> None:
    control.send(json.dumps(message, separators=(",", ":")).encode())


def _limit(header: dict[str, object]) -> None:
    """Lower this process's limits to the request's; limits only ever go down."""
    for name, kind in (("memory_bytes", resource.RLIMIT_DATA), ("cpu_seconds", resource.RLIMIT_CPU)):
        value = header.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            _, hard = resource.getrlimit(kind)
            ceiling = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(kind, (ceiling, ceiling))


def _limit_cpu_from_now(header: dict[str, object]) -> None:
    """Limit this process's CPU time to what it has used plus the request's ``cpu_seconds``, for a conversion
    made in place; the process is replaced after it, so the limit never has to rise again."""
    value = header.get("cpu_seconds")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return
    used = resource.getrusage(resource.RUSAGE_SELF)
    ceiling = math.ceil(used.ru_utime + used.ru_stime) + value
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    if hard != resource.RLIM_INFINITY:
        ceiling = min(ceiling, hard)
    resource.setrlimit(resource.RLIMIT_CPU, (ceiling, hard))


def converted(converter: Converter, header: dict[str, object], body: bytes) -> tuple[dict[str, object], list[bytes]]:
    """The converter's reply to one request, or the failure that explains why there is none."""
    try:
        return converter.convert(header, body)
    except Malformed as error:
        return _failure("malformed", str(error)), []
    except Unsupported as error:
        return _failure("unsupported", str(error)), []
    except LimitExceeded, MemoryError, RecursionError:
        return _failure("limit", "the content needs more memory or nesting than the limits"), []
    except Exception as error:  # noqa: BLE001 - every conversion failure is reported, never raised
        return _failure("malformed", f"the conversion failed: {type(error).__name__}"), []


def respond(
    converter: Converter, request: BinaryIO, reply: BinaryIO, *, limited: bool = False, in_place: bool = False
) -> None:
    """Read one request frame, convert it and write one reply frame. With ``limited``, first lower this
    process's limits to the request's and make it non-dumpable, before anything of the content is converted;
    ``in_place``, limit only the CPU time the conversion may add."""
    attachments: list[bytes]
    try:
        header, body = decode_request(request, MAX_HEADER_BYTES, MAX_BODY_BYTES)
    except ProtocolViolation as error:
        outcome, attachments = _failure("malformed", f"the request is invalid: {error}"), []
    else:
        if limited:
            _limit(header)
            make_undumpable()
        elif in_place:
            _limit_cpu_from_now(header)
        outcome, attachments = converted(converter, header, body)
    reply.write(encode_reply(outcome, attachments))
    reply.flush()


def _child(converter: Converter, control: socket.socket, request_fd: int, reply_fd: int) -> int:
    control.close()
    with os.fdopen(request_fd, "rb") as request, os.fdopen(reply_fd, "wb") as reply:
        respond(converter, request, reply, limited=True)
    return 0


def _status(raw: int) -> int:
    return os.waitstatus_to_exitcode(raw)


def _reap(control: socket.socket, children: dict[int, int]) -> None:
    while children:
        try:
            pid, raw = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        if (number := children.pop(pid, None)) is not None:
            _send(control, {"id": number, "exit": _status(raw)})


def serve_forks(converter: Converter, control: socket.socket) -> int:
    """Fork a child for each request until the service closes the channel."""
    children: dict[int, int] = {}
    selector = selectors.DefaultSelector()
    selector.register(control, selectors.EVENT_READ)
    while True:
        if selector.select(_POLL_SECONDS):
            message, descriptors, _, _ = socket.recv_fds(control, MAX_MESSAGE_BYTES, 2)
            if not message:
                for pid in children:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
                return 0
            command = json.loads(message)
            if "kill" in command:
                for pid, number in children.items():
                    if number == command["kill"]:
                        with contextlib.suppress(ProcessLookupError):
                            os.kill(pid, signal.SIGKILL)
                continue
            if len(descriptors) != 2:
                for descriptor in descriptors:
                    os.close(descriptor)
                continue
            request_fd, reply_fd = descriptors
            pid = os.fork()
            if pid == 0:
                status = 1
                try:
                    status = _child(converter, control, request_fd, reply_fd)
                finally:
                    os._exit(status)
            os.close(request_fd)
            os.close(reply_fd)
            children[pid] = int(command["id"])
        _reap(control, children)


def serve_in_place(converter: Converter, control: socket.socket) -> int:
    """Convert each request in this process, one at a time, until the service closes the channel."""
    while True:
        message, descriptors, _, _ = socket.recv_fds(control, MAX_MESSAGE_BYTES, 2)
        if not message:
            return 0
        command = json.loads(message)
        if len(descriptors) != 2 or "id" not in command:
            for descriptor in descriptors:
                os.close(descriptor)
            continue
        request_fd, reply_fd = descriptors
        with os.fdopen(request_fd, "rb") as request, os.fdopen(reply_fd, "wb") as reply:
            respond(converter, request, reply, in_place=True)
        _send(control, {"id": command["id"], "exit": 0})


def load_docling(config: dict[str, Any]) -> Converter:
    """Docling's PDF converter, with the pinned models from ``models_path`` and nothing downloaded."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from grenslan.extraction.layout_convert import DoclingConverter

    return DoclingConverter(config)


def main(load: Loader = load_docling) -> int:
    try:
        make_undumpable()
    except OSError:
        return CONFINEMENT_UNAVAILABLE
    warnings.simplefilter("ignore")
    logging.disable(logging.CRITICAL)
    control = socket.socket(fileno=os.dup(0))
    os.close(0)
    with control:
        first = control.recv(MAX_MESSAGE_BYTES)
        if not first:
            return 0
        config = json.loads(first)
        if not isinstance(config, dict) or not isinstance(config.get("models_path"), str):
            _send(control, {"status": "unavailable", "message": "the layout template was configured without models"})
            return 0
        from grenslan.extraction.layout_models import verify

        if problems := verify(Path(config["models_path"])):
            _send(control, {"status": "unavailable", "message": "; ".join(problems)[:1000]})
            return 0
        try:
            converter = load(config)
        except Exception as error:  # noqa: BLE001 - a template that cannot load reports why and ends
            _send(
                control,
                {"status": "unavailable", "message": f"the layout models did not load ({type(error).__name__})"},
            )
            return 0
        _send(control, {"status": "ready", "pid": os.getpid()})
        if config.get("device", "cpu") == "cpu":
            return serve_forks(converter, control)
        return serve_in_place(converter, control)


def document_builder(header: dict[str, object]) -> DocumentBuilder:
    """A builder for one PDF conversion reply, within the request's output and item limits."""
    max_items = header.get("max_items", 1000)
    max_output = header.get("max_output", 1 << 20)
    pages = header.get("pages")
    return DocumentBuilder(
        "pdf",
        output_bytes=max_output if isinstance(max_output, int) else 1 << 20,
        max_items=max_items if isinstance(max_items, int) else 1000,
        page=pages[0] if isinstance(pages, list) and len(pages) == 1 else None,
    )


if __name__ == "__main__":
    sys.exit(main())
