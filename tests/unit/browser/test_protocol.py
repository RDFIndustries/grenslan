"""The bounded protocol between the service and a browser worker's controller host (AD-437)."""

from __future__ import annotations

import asyncio
import json
import struct
import time
from typing import Any

import pytest

from grenslan.browser.protocol import (
    CHUNK_BYTES,
    MAX_FRAME_BYTES,
    MAX_REPLY_BYTES,
    ProtocolViolation,
    ReplyAssembler,
    check_bounds,
    decode,
    encode,
    read_frame,
    reply_frames,
    write_frame,
)
from grenslan.browser.write_guard import Refusal
from grenslan.providers.contract import (
    BrowserPage,
    BrowserRepresentation,
    BrowserSession,
    Click,
    Element,
    ElementFacts,
    FrameContent,
    InteractionRequest,
    InteractionResult,
    Issue,
    Link,
    Observation,
    ProviderResult,
    Screenshot,
    StagedResource,
)
from grenslan.search.urls import MAX_URL_CHARS


def reader_with(data: bytes, *, eof: bool = True) -> asyncio.StreamReader:
    reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES + 8)
    reader.feed_data(data)
    if eof:
        reader.feed_eof()
    return reader


def framed(body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + body


def page(**changes: Any) -> BrowserPage:
    values: dict[str, Any] = {
        "session": "s1",
        "page_state": "p1",
        "url": "https://example.test/",
        "observed_at": "2026-12-13T00:00:00Z",
        "complete": True,
        "title": "Example",
    }
    values.update(changes)
    return BrowserPage(**values)


STAGED = StagedResource("h1", "image/png", 10, "ab" * 32)

RESULTS: list[tuple[Any, Any]] = [
    (ProviderResult[BrowserSession], ProviderResult("completed", BrowserSession("s1", "open", "default"))),
    (ProviderResult[None], ProviderResult("completed", None)),
    (ProviderResult[BrowserPage], ProviderResult("partial", page(), (Issue("timeout", "slow", outputs=("text",)),))),
    (
        ProviderResult[Observation],
        ProviderResult(
            "completed",
            Observation(
                page(),
                text="hello",
                links=(Link("https://a.test/", "https://a.test/", "external", "a"),),
                elements=(Element("e1", "button", "Go", None, ("click",), ElementFacts("button", "https://a.test")),),
                staged=(BrowserRepresentation("image", STAGED),),
                frames=(FrameContent("https://f.test/", False, "frame text"),),
            ),
        ),
    ),
    (ProviderResult[InteractionResult], ProviderResult("completed", InteractionResult(page(), "observed", False))),
    (ProviderResult[Screenshot], ProviderResult("completed", Screenshot(page(), STAGED))),
    (tuple[tuple[Refusal, ...], int], ((Refusal("POST", "https://a.test"),), 3)),
    (InteractionRequest, InteractionRequest("s1", "p1", Click("e1"), "effect")),
]


async def test_a_frame_at_the_cap_is_read() -> None:
    body = json.dumps({"x": "a" * (MAX_FRAME_BYTES - 10)}).encode()
    body = body[: MAX_FRAME_BYTES - 2] + b'"}' if len(body) > MAX_FRAME_BYTES else body
    message = json.loads(body)
    reader = reader_with(framed(json.dumps(message).encode()))
    assert await read_frame(reader, time.monotonic() + 5) == message


async def test_a_length_over_the_cap_is_refused_before_the_body_is_read() -> None:
    reader = reader_with(struct.pack(">I", 4 * 1024**3 - 1) + b"0123456789", eof=False)
    with pytest.raises(ProtocolViolation) as raised:
        await read_frame(reader, time.monotonic() + 5)
    assert raised.value.kind == "oversized"
    assert await reader.readexactly(10) == b"0123456789", "the body was never read"


async def test_a_body_that_stops_short_times_out() -> None:
    reader = reader_with(struct.pack(">I", 100) + b"0123456789", eof=False)
    started = time.monotonic()
    with pytest.raises(ProtocolViolation) as raised:
        await read_frame(reader, started + 0.2)
    assert raised.value.kind == "timeout"
    assert time.monotonic() - started < 1


async def test_eof_mid_body_is_truncated() -> None:
    with pytest.raises(ProtocolViolation) as raised:
        await read_frame(reader_with(struct.pack(">I", 100) + b"0123456789"), time.monotonic() + 5)
    assert raised.value.kind == "truncated"


@pytest.mark.parametrize("body", [b"{not json", b"[1, 2]", b'"text"', b"\xff\xfe"])
async def test_malformed_json_and_a_non_object_are_malformed(body: bytes) -> None:
    with pytest.raises(ProtocolViolation) as raised:
        await read_frame(reader_with(framed(body)), time.monotonic() + 5)
    assert raised.value.kind == "malformed"


async def test_write_frame_refuses_an_oversized_message_before_writing() -> None:
    class Writer:
        written = b""

        def write(self, data: bytes) -> None:
            self.written += data

        async def drain(self) -> None:
            return None

    writer = Writer()
    with pytest.raises(ProtocolViolation) as raised:
        await write_frame(writer, {"x": "a" * MAX_FRAME_BYTES})
    assert raised.value.kind == "oversized"
    assert writer.written == b""


@pytest.mark.parametrize(("kind", "value"), RESULTS)
def test_encode_decode_round_trips_each_controller_result(kind: Any, value: Any) -> None:
    assert decode(kind, json.loads(json.dumps(encode(value)))) == value


def test_decode_refuses_unknown_fields_and_wrong_types() -> None:
    data = encode(page())
    with pytest.raises(ProtocolViolation, match="malformed"):
        decode(BrowserPage, {**data, "extra": 1})
    with pytest.raises(ProtocolViolation, match="malformed"):
        decode(BrowserPage, {**data, "complete": "yes"})
    with pytest.raises(ProtocolViolation, match="malformed"):
        decode(BrowserPage, {**data, "http_status": True})
    with pytest.raises(ProtocolViolation, match="malformed"):
        decode(BrowserPage, {k: v for k, v in data.items() if k != "url"})
    with pytest.raises(ProtocolViolation, match="malformed"):
        decode(ProviderResult[BrowserPage], {"outcome": "won", "value": None, "issues": []})
    with pytest.raises(ProtocolViolation, match="malformed"):
        decode(InteractionRequest, {**encode(RESULTS[-1][1]), "action": {"type": "Exec", "element": "e1"}})


def observation(**changes: Any) -> Observation:
    values: dict[str, Any] = {"page": page()}
    values.update(changes)
    return Observation(**values)


def frames(count: int, url: str = "https://f{}.test/") -> tuple[FrameContent, ...]:
    return tuple(FrameContent(url.format(i), False) for i in range(count))


LONG = "https://a.test/" + "a" * MAX_URL_CHARS


@pytest.mark.parametrize(
    "result",
    [
        ProviderResult("completed", page(url=LONG)),
        ProviderResult("completed", page(title="t" * 1026)),
        ProviderResult("completed", observation(frames=frames(17))),
        ProviderResult("completed", observation(links=(Link("https://a.test/", None, "unknown"),) * 202)),
        ProviderResult("completed", observation(elements=tuple(Element(f"e{i}") for i in range(202)))),
        ProviderResult("completed", observation(frames=(FrameContent(LONG, False),))),
    ],
)
def test_check_bounds_refuses_each_oversized_field(result: ProviderResult[Any]) -> None:
    with pytest.raises(ProtocolViolation) as raised:
        check_bounds(result)
    assert raised.value.kind == "bound"


def test_check_bounds_accepts_a_result_at_its_bounds() -> None:
    check_bounds(
        ProviderResult(
            "completed",
            observation(
                frames=frames(16),
                elements=tuple(Element(f"e{i}") for i in range(201)),
            ),
        )
    )


def test_a_large_reply_spans_frames_and_is_reassembled() -> None:
    text = json.dumps({"value": "x" * (3 * MAX_FRAME_BYTES)})
    frames = reply_frames(7, text)
    assert len(frames) >= 4
    assert all(len(json.dumps(frame).encode()) <= MAX_FRAME_BYTES for frame in frames)
    assembler = ReplyAssembler()
    results = [assembler.add(frame) for frame in frames]
    assert results[:-1] == [None] * (len(frames) - 1)
    assert results[-1] == json.loads(text)


def test_a_reply_past_its_total_cap_is_oversized() -> None:
    assembler = ReplyAssembler()
    part = "x" * (MAX_FRAME_BYTES // 2)
    for _ in range(MAX_REPLY_BYTES // len(part)):
        assembler.add({"kind": "reply", "id": 1, "part": part, "more": True})
    with pytest.raises(ProtocolViolation) as raised:
        assembler.add({"kind": "reply", "id": 1, "part": part, "more": True})
    assert raised.value.kind == "oversized"


def test_a_full_chunk_frame_fits_in_a_frame() -> None:
    import base64

    frame = {"kind": "chunk", "stage": 2**31, "data": base64.b64encode(b"x" * CHUNK_BYTES).decode("ascii")}
    assert len(json.dumps(frame).encode()) <= MAX_FRAME_BYTES
