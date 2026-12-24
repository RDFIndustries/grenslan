"""The bounded protocol between the service and a browser worker's controller host (AD-437).

The Playwright client runs inside the confined worker, so a page's data never
reaches the service process except as the messages defined here. Every frame
is a 4-byte big-endian length followed by a UTF-8 JSON object of at most
``MAX_FRAME_BYTES``; a length over that is refused before its body is read,
and every read has a deadline. A reply larger than one frame is sent in parts,
reassembled under ``MAX_REPLY_BYTES`` in total.

Values cross as JSON built from the contract's dataclasses by ``encode`` and
read back by ``decode``, which is driven by the dataclasses' type hints and
refuses unknown or missing fields, wrong types and values outside a
``Literal``; the dataclasses' own checks run as they are rebuilt.
``check_bounds`` then re-checks the bounds the controller promises, since the
service treats every value from a worker as untrusted. Any breach raises
``ProtocolViolation``, after which the service stops the worker.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import struct
import time
import types
import typing
from collections.abc import Mapping
from typing import Any, Literal, TypeVar, Union, cast, get_args, get_origin, get_type_hints

from grenslan.browser.observation import COLLECT_LIMIT, FACT_OPTIONS, FACT_STRING_CHARS, MAX_FRAMES, STRING_CHARS
from grenslan.browser.write_guard import MAX_REFUSALS
from grenslan.providers.contract import (
    BrowserPage,
    ElementFacts,
    FormFacts,
    FrameContent,
    Issue,
    Observation,
    ProviderResult,
)
from grenslan.search.urls import MAX_URL_CHARS

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 1024 * 1024
# Raw bytes of staged output per chunk frame: base64 makes them 4/3 as long, leaving 4 KiB of the frame for its
# other fields.
CHUNK_BYTES = 765 * 1024
# Frames a worker may send during one call, other than chunks of staged output, before it counts as a flood.
MAX_FRAMES_PER_CALL = 4096
# The most a reply spanning several frames may hold in total.
MAX_REPLY_BYTES = 32 * 1024 * 1024
# The JSON arrays and objects a reply may hold, counted before it is decoded: decoding builds a Python object for
# each, so a reply of nothing but empty brackets would otherwise cost far more memory than its bytes. The largest
# result the controller sends, an observation with every list and frame full, holds about 20,000.
MAX_REPLY_CONTAINERS = 100_000
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
# Room a reply part leaves for the frame's other fields and the JSON escaping of its text.
_PART_CHARS = MAX_FRAME_BYTES // 8
# The longest page title the controller returns.
TITLE_CHARS = 1025

_HEADER = struct.Struct(">I")
T = TypeVar("T")

ViolationKind = Literal["oversized", "truncated", "timeout", "malformed", "unexpected", "bound"]


@dataclasses.dataclass(frozen=True)
class WorkerConnection:
    """A started worker's connection to its controller host, after its ``hello``."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    browser_version: str
    # What the browser reports of itself, when the worker was started to tell it (``report_identity``).
    native_identity: Mapping[str, Any] | None = None


class ProtocolViolation(Exception):
    """A worker broke the protocol; ``kind`` says how. The message never carries the worker's data."""

    def __init__(self, kind: ViolationKind, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind: ViolationKind = kind


async def read_frame(reader: asyncio.StreamReader, deadline_monotonic: float) -> dict[str, Any]:
    """Read one frame, refusing a length over ``MAX_FRAME_BYTES`` before its body, and anything late."""
    header = await _read_exactly(reader, _HEADER.size, deadline_monotonic)
    (length,) = _HEADER.unpack(header)
    if length > MAX_FRAME_BYTES:
        raise ProtocolViolation("oversized", f"a frame of {length} bytes")
    body = await _read_exactly(reader, length, deadline_monotonic)
    try:
        message = json.loads(body.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise ProtocolViolation("malformed", "a frame that is not UTF-8 JSON") from None
    if not isinstance(message, dict):
        raise ProtocolViolation("malformed", "a frame that is not a JSON object")
    return message


async def _read_exactly(reader: asyncio.StreamReader, count: int, deadline_monotonic: float) -> bytes:
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise ProtocolViolation("timeout")
    try:
        return await asyncio.wait_for(reader.readexactly(count), remaining)
    except TimeoutError:
        raise ProtocolViolation("timeout") from None
    except asyncio.IncompleteReadError:
        raise ProtocolViolation("truncated") from None


class FrameWriter(typing.Protocol):
    def write(self, data: bytes) -> None: ...
    async def drain(self) -> None: ...


async def write_frame(writer: FrameWriter, message: Mapping[str, Any]) -> None:
    """Write one frame; a message over ``MAX_FRAME_BYTES`` is refused before anything is written."""
    # ASCII JSON: a page can hand the controller a lone surrogate, which has no UTF-8 encoding but has an escape.
    body = json.dumps(message, separators=(",", ":")).encode("ascii")
    if len(body) > MAX_FRAME_BYTES:
        raise ProtocolViolation("oversized", f"a frame of {len(body)} bytes")
    writer.write(_HEADER.pack(len(body)) + body)
    await writer.drain()


def reply_text(payload: Mapping[str, Any]) -> str:
    """A reply's payload as ASCII JSON text, so every part of it fits its frame however the characters are escaped."""
    return json.dumps(payload, separators=(",", ":"))


def reply_frames(request_id: int, payload_json: str) -> list[dict[str, Any]]:
    """The frames of a reply whose payload is the JSON text ``payload_json``, each within ``MAX_FRAME_BYTES``."""
    parts = [payload_json[start : start + _PART_CHARS] for start in range(0, len(payload_json), _PART_CHARS)] or [""]
    return [
        {"kind": "reply", "id": request_id, "part": part, "more": index < len(parts) - 1}
        for index, part in enumerate(parts)
    ]


class ReplyAssembler:
    """Joins a reply's parts, refusing one larger than ``MAX_REPLY_BYTES`` in total."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._size = 0

    def add(self, frame: Mapping[str, Any]) -> Any | None:
        """Add a reply frame; the decoded payload once its last part arrives, else None."""
        part, more = frame.get("part"), frame.get("more")
        if not isinstance(part, str) or not isinstance(more, bool):
            raise ProtocolViolation("malformed", "a reply frame without its part")
        self._size += len(part.encode("utf-8"))
        if self._size > MAX_REPLY_BYTES:
            raise ProtocolViolation("oversized", "a reply over its total limit")
        self._parts.append(part)
        if more:
            return None
        text = "".join(self._parts)
        self._parts, self._size = [], 0
        outside_strings = _JSON_STRING.sub("", text)
        if outside_strings.count("[") + outside_strings.count("{") > MAX_REPLY_CONTAINERS:
            raise ProtocolViolation("oversized", "a reply with more arrays and objects than its limit")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise ProtocolViolation("malformed", "a reply that is not JSON") from None


# The key that names a dataclass's class in its encoding; no Python field name can be it.
CLASS_KEY = "@type"


def encode(value: object) -> Any:
    """``value`` as JSON-ready data. A dataclass carries its class name, so a union of them can be decoded."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        data: dict[str, Any] = {CLASS_KEY: type(value).__name__}
        for field in dataclasses.fields(value):
            data[field.name] = encode(getattr(value, field.name))
        return data
    if isinstance(value, tuple | list):
        return [encode(item) for item in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    raise TypeError(f"{type(value).__name__} cannot be encoded")


def decode[T](kind: type[T] | Any, data: Any) -> T:
    """Rebuild a value of type ``kind`` from ``data``; anything that does not match it exactly is malformed."""
    try:
        return cast("T", _decode(kind, data, {}))
    except ProtocolViolation:
        raise
    except (TypeError, ValueError) as error:
        raise ProtocolViolation("malformed", type(error).__name__) from None


def _decode(kind: Any, data: Any, bound: dict[Any, Any]) -> Any:
    if isinstance(kind, TypeVar):
        kind = bound.get(kind, Any)
    if kind is Any:
        raise ProtocolViolation("malformed", "a value of no declared type")
    if kind is None or kind is type(None):
        if data is not None:
            raise ProtocolViolation("malformed", "a value where none is allowed")
        return None
    origin = get_origin(kind)
    if origin is Literal:
        if data not in get_args(kind) or isinstance(data, bool) != any(isinstance(a, bool) for a in get_args(kind)):
            raise ProtocolViolation("malformed", "a value outside its vocabulary")
        return data
    if origin in (Union, types.UnionType):
        return _decode_union(get_args(kind), data, bound)
    if origin is tuple:
        if not isinstance(data, list):
            raise ProtocolViolation("malformed", "a sequence that is not a list")
        arguments = get_args(kind)
        if len(arguments) == 2 and arguments[1] is Ellipsis:
            return tuple(_decode(arguments[0], item, bound) for item in data)
        if len(arguments) != len(data):
            raise ProtocolViolation("malformed", "a tuple of the wrong length")
        return tuple(_decode(argument, item, bound) for argument, item in zip(arguments, data, strict=True))
    if _dataclass_type(origin):
        parameters = getattr(origin, "__parameters__", ())
        return _decode_dataclass(origin, data, dict(zip(parameters, get_args(kind), strict=False)))
    if _dataclass_type(kind):
        return _decode_dataclass(kind, data, {})
    if kind is bool:
        if not isinstance(data, bool):
            raise ProtocolViolation("malformed", "a value that is not a bool")
        return data
    if kind is int:
        if isinstance(data, bool) or not isinstance(data, int):
            raise ProtocolViolation("malformed", "a value that is not an integer")
        return data
    if kind is float:
        if isinstance(data, bool) or not isinstance(data, int | float):
            raise ProtocolViolation("malformed", "a value that is not a number")
        return float(data)
    if kind is str:
        if not isinstance(data, str):
            raise ProtocolViolation("malformed", "a value that is not a string")
        return data
    raise ProtocolViolation("malformed", f"a value of the undeclared type {kind!r}")


def _dataclass_type(kind: Any) -> typing.TypeGuard[type[Any]]:
    return isinstance(kind, type) and dataclasses.is_dataclass(kind)


def _decode_union(members: tuple[Any, ...], data: Any, bound: dict[Any, Any]) -> Any:
    members = tuple(bound.get(member, Any) if isinstance(member, TypeVar) else member for member in members)
    if all(member is type(None) for member in members):
        return _decode(None, data, bound)
    if len(members) == 2 and type(None) in members:
        # An optional value: anything but None is decoded as the one other type, which may itself be generic.
        (other,) = (member for member in members if member is not type(None))
        return None if data is None else _decode(other, data, bound)
    if data is None:
        if type(None) in members:
            return None
        raise ProtocolViolation("malformed", "a missing value")
    if isinstance(data, dict):
        name = data.get(CLASS_KEY)
        named = [member for member in members if _dataclass_type(member) and member.__name__ == name]
        if len(named) != 1:
            raise ProtocolViolation("malformed", "a value of no declared kind")
        return _decode_dataclass(named[0], data, bound)
    for member in members:
        if member is type(None) or _dataclass_type(member):
            continue
        try:
            return _decode(member, data, bound)
        except ProtocolViolation:
            continue
    raise ProtocolViolation("malformed", "a value of no declared kind")


def _decode_dataclass(kind: type[Any], data: Any, bound: dict[Any, Any]) -> Any:
    if not isinstance(data, dict) or data.get(CLASS_KEY) != kind.__name__:
        raise ProtocolViolation("malformed", f"a value that is not a {kind.__name__}")
    hints = get_type_hints(kind)
    fields = [field for field in dataclasses.fields(kind) if field.init]
    if set(data) != {CLASS_KEY, *(field.name for field in fields)}:
        raise ProtocolViolation("malformed", f"a {kind.__name__} with other fields")
    return kind(**{field.name: _decode(hints[field.name], data[field.name], bound) for field in fields})


# Every other string and list a result carries: the observation script cuts strings to STRING_CHARS (URLs to
# MAX_URL_CHARS), element facts to FACT_STRING_CHARS and a select's options to FACT_OPTIONS; the controller's own
# lists (issues, headers, refusals, brands) are far shorter. An issue's message may quote an address.
_SEQUENCE_ITEMS = max(COLLECT_LIMIT, FACT_OPTIONS, MAX_REFUSALS)
_STRING_CHARS = max(STRING_CHARS, MAX_URL_CHARS)
_MESSAGE_CHARS = 4 * _STRING_CHARS


def check_bounds(result: object, *, text_chars: int | None = None) -> None:
    """Refuse a decoded controller result that breaks a bound the controller promises (AD-437).

    ``text_chars`` is the observation's ``max_chars``: its text and each frame's text are read to one more
    character than that, to tell a cut text from a whole one.
    """
    _check_walk(result, text_chars)
    value = result.value if isinstance(result, ProviderResult) else result
    page = getattr(value, "page", value)
    if isinstance(page, BrowserPage):
        _url(page.url)
        # A navigation reads at most TITLE_CHARS of the title; an observation's strings are cut to STRING_CHARS.
        title_chars = STRING_CHARS if isinstance(value, Observation) else TITLE_CHARS
        if page.title is not None and len(page.title) > title_chars:
            raise ProtocolViolation("bound", "a title over its limit")
        for download in page.downloads:
            _url(download.requested_url)
            if download.final_url is not None:
                _url(download.final_url)
    if isinstance(value, Observation):
        if len(value.frames) > MAX_FRAMES:
            raise ProtocolViolation("bound", "frames over their limit")
        for items in (value.headings, value.links, value.elements):
            if len(items) > COLLECT_LIMIT:
                raise ProtocolViolation("bound", "a list over its limit")
        for link in value.links:
            _url(link.original_url)
            if link.resolved_url is not None:
                _url(link.resolved_url)
        for frame in value.frames:
            _url(frame.url)
            if len(frame.headings) > COLLECT_LIMIT or len(frame.links) > COLLECT_LIMIT:
                raise ProtocolViolation("bound", "a frame's list over its limit")
            for link in frame.links:
                _url(link.original_url)
                if link.resolved_url is not None:
                    _url(link.resolved_url)


def _check_walk(value: object, text_chars: int | None) -> None:
    """Check every string and list in ``value``, a decoded result, against the bounds above."""
    pending: list[tuple[object, int]] = [(value, _STRING_CHARS)]
    while pending:
        item, chars = pending.pop()
        if isinstance(item, str):
            if len(item) > chars:
                raise ProtocolViolation("bound", "a string over its limit")
        elif isinstance(item, tuple):
            if len(item) > _SEQUENCE_ITEMS:
                raise ProtocolViolation("bound", "a list over its limit")
            pending.extend((element, chars) for element in item)
        elif dataclasses.is_dataclass(item) and not isinstance(item, type):
            for field in dataclasses.fields(item):
                pending.append((getattr(item, field.name), _field_chars(item, field.name, text_chars)))


def _field_chars(item: object, name: str, text_chars: int | None) -> int:
    if name == "text" and isinstance(item, Observation | FrameContent):
        return MAX_REPLY_BYTES if text_chars is None else text_chars + 1
    if name == "message" and isinstance(item, Issue):
        return _MESSAGE_CHARS
    if isinstance(item, ElementFacts | FormFacts):
        return FACT_STRING_CHARS
    return _STRING_CHARS


def _url(url: str) -> None:
    if len(url) > MAX_URL_CHARS:
        raise ProtocolViolation("bound", "a URL over its limit")
