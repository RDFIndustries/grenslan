"""The parser worker's wire protocol and the service's re-validation of its replies (gate E-G08)."""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable

import pytest

from grenslan.extraction.protocol import (
    MAX_BLOCKS,
    PROTOCOL_VERSION,
    ProtocolViolation,
    decode_request,
    encode_reply,
    encode_request,
)
from grenslan.extraction.replies import (
    Attachment,
    Block,
    DocLink,
    Document,
    HostFailure,
    Inspected,
    Node,
    parse_frame,
    parse_reply,
)

pytestmark = pytest.mark.gate("E-G08")


def document(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "format": "html",
        "metadata": {"title": "Golden", "author": "A. Writer", "language": "en"},
        "blocks": [
            {"kind": "heading", "text": "Golden", "level": 1},
            {"kind": "paragraph", "text": "See A."},
            {"kind": "heading", "text": "Details", "level": 2},
        ],
        "links": [{"url": "https://example.test/a", "text": "A", "block": 2}],
        "nodes": [],
        "columns": [],
        "tables": [],
        "truncated": False,
        "listing_truncated": False,
    }
    value.update(overrides)
    return value


def reply(**overrides: object) -> bytes:
    return json.dumps(document(**overrides)).encode()


def test_round_trip_request() -> None:
    body = b"<html><body>hello</body></html>"
    header, read = decode_request(io.BytesIO(encode_request({"format": "html"}, body)), 4096, 1024)
    assert header == {"format": "html", "size": len(body)}
    assert read == body


def test_request_longer_than_declared_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        decode_request(io.BytesIO(encode_request({"format": "html"}, b"x" * 2048)), 4096, 1024)


def test_truncated_request_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        decode_request(io.BytesIO(encode_request({"format": "html"}, b"abcdef")[:-2]), 4096, 1024)


def test_a_document_reply_is_accepted() -> None:
    parsed = parse_reply(reply(), max_items=10)
    assert parsed == Document(
        format="html",
        metadata={"title": "Golden", "author": "A. Writer", "language": "en"},
        blocks=(
            Block("heading", "Golden", level=1),
            Block("paragraph", "See A."),
            Block("heading", "Details", level=2),
        ),
        links=(DocLink("https://example.test/a", "A", 2),),
        nodes=(),
        columns=(),
        truncated=False,
    )


def test_a_structured_reply_is_accepted() -> None:
    raw = reply(
        format="json",
        blocks=[{"kind": "value", "text": "1", "path": "/a"}],
        links=[],
        nodes=[{"path": "", "type": "object", "count": 1}],
    )
    parsed = parse_reply(raw, max_items=10)
    assert isinstance(parsed, Document)
    assert parsed.nodes == (Node("", "object", 1),)
    assert parsed.blocks == (Block("value", "1", path="/a"),)


def test_error_reply_becomes_host_failure() -> None:
    raw = json.dumps(
        {"protocol": PROTOCOL_VERSION, "status": "error", "code": "malformed", "message": "bad markup"}
    ).encode()
    assert parse_reply(raw, max_items=10) == HostFailure("malformed", "bad markup")


@pytest.mark.parametrize(
    "raw",
    [
        reply(extra=1),
        reply(metadata={"title": "t", "color": "red"}),
        reply(blocks=[{"kind": "paragraph", "text": "x", "id": 3}]),
    ],
)
def test_unknown_key_is_refused(raw: bytes) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


@pytest.mark.parametrize(
    "raw",
    [
        reply(metadata={"title": "t" * 2049}),
        reply(blocks=[{"kind": "paragraph", "text": "h" * 65537}]),
        reply(blocks=[{"kind": "value", "text": "1", "path": "/" + "p" * 4096}]),
        reply(links=[{"url": "https://e.test/" + "a" * 8192, "text": "x"}]),
        json.dumps({"protocol": PROTOCOL_VERSION, "status": "error", "code": "limit", "message": "m" * 513}).encode(),
    ],
)
def test_an_overlong_field_is_refused(raw: bytes) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


def test_too_many_links_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(
            reply(links=[{"url": f"https://e.test/{n}", "text": "", "block": 1} for n in range(11)]), max_items=10
        )


def test_wrong_protocol_version_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(protocol=1), max_items=10)


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b"\xff\xfe", b"[" * 100 + b"]" * 100])
def test_not_json_is_refused(raw: bytes) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


@pytest.mark.parametrize("level", [0, 7, "1", True])
def test_heading_level_out_of_range_is_refused(level: object) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(blocks=[{"kind": "heading", "level": level, "text": "x"}]), max_items=10)


def test_control_characters_are_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(metadata={"title": "a\x00b"}), max_items=10)


def test_a_negative_record_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(format="csv", blocks=[{"kind": "record", "text": "x", "record": -1}], links=[]), max_items=10)


def test_a_huge_integer_is_refused() -> None:
    raw = reply(format="csv", blocks=[{"kind": "record", "text": "x", "record": 7}], links=[])
    raw = raw.replace(b'"record": 7', b'"record": ' + b"1" * 5000)
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


@pytest.mark.parametrize(
    "blocks",
    [
        [{"kind": "heading", "text": "no level"}],
        [{"kind": "paragraph", "text": "a level", "level": 2}],
        [{"kind": "element", "text": "no path"}],
        [{"kind": "paragraph", "text": "a path", "path": "/a"}],
        [{"kind": "value", "text": "1"}, {"kind": "value", "text": "2", "path": "/1"}],
        [{"kind": "record", "text": "no record"}],
        [{"kind": "paragraph", "text": "a record", "record": 1}],
        [{"kind": "record", "text": "a", "record": 2}, {"kind": "record", "text": "b", "record": 2}],
        [{"kind": "value", "text": "1", "path": ""}],
        [{"kind": "sidebar", "text": "unknown kind"}],
    ],
)
def test_a_block_with_fields_its_kind_does_not_have_is_refused(blocks: list[object]) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(blocks=blocks, links=[]), max_items=10)


def test_a_bare_scalar_is_a_value_block_without_a_path() -> None:
    parsed = parse_reply(reply(format="json", blocks=[{"kind": "value", "text": "42"}], links=[]), max_items=10)
    assert isinstance(parsed, Document)
    assert parsed.blocks == (Block("value", "42"),)


@pytest.mark.parametrize("block", [0, 4])
def test_a_link_to_a_missing_block_is_refused(block: int) -> None:
    with pytest.raises(ProtocolViolation):
        parse_reply(reply(links=[{"url": "https://e.test/", "text": "", "block": block}]), max_items=10)


@pytest.mark.parametrize("escaped", ["\\udc80", "\\ud800x", "\\u0085", "\\u009b", "\\u202e", "\\u2066"])
def test_unpaired_surrogates_c1_controls_and_bidi_controls_are_refused(escaped: str) -> None:
    raw = reply(metadata={"title": "PLACEHOLDER"}).replace(b"PLACEHOLDER", escaped.encode())
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)


def test_a_reply_without_the_truncation_flag_is_refused() -> None:
    value = json.loads(reply())
    del value["truncated"]
    with pytest.raises(ProtocolViolation):
        parse_reply(json.dumps(value).encode(), max_items=10)


def refusal_cost(raw: bytes, max_items: int) -> float:
    """How many times longer refusing ``raw`` takes than decoding and freeing it, the least any check spends.

    Measured in this process's CPU time, so other processes competing for the machine do not count, and the runs
    alternate so a slow spell falls on both. The best of five runs of each, so a garbage collection in either does
    not decide the result.
    """

    def decode() -> None:
        json.loads(raw)

    def refuse() -> None:
        with pytest.raises(ProtocolViolation):
            parse_reply(raw, max_items=max_items)

    def timed(run: Callable[[], None]) -> float:
        started = time.process_time()
        run()
        return time.process_time() - started

    refusals: list[float] = []
    decodes: list[float] = []
    for _ in range(5):
        refusals.append(timed(refuse))
        decodes.append(timed(decode))
    return min(refusals) / min(decodes)


def test_a_reply_with_many_items_is_refused_quickly() -> None:
    """The service checks replies on its event loop, so a hostile one must not hold it."""
    raw = reply(links=[{"url": "h", "text": "", "block": 1}] * 45000)
    with pytest.raises(ProtocolViolation, match="more items"):
        parse_reply(raw, max_items=1000)
    assert refusal_cost(raw, 1000) < 3


def test_a_deep_reply_is_refused_quickly() -> None:
    raw = reply(metadata={"title": "t"}).replace(b'"nodes": [', b'"nodes": [' + b"[" * 200_000 + b"]" * 200_000)
    started = time.perf_counter()
    with pytest.raises(ProtocolViolation):
        parse_reply(raw, max_items=10)
    assert time.perf_counter() - started < 0.5  # about 0.01 s; the bound only catches a scan of the whole reply


def test_a_reply_with_many_values_outside_the_lists_is_refused_quickly() -> None:
    raw = reply(metadata={"title": "PLACEHOLDER"}).replace(b'"PLACEHOLDER"', json.dumps([[0]] * 100_000).encode())
    assert refusal_cost(raw, 10) < 3


def test_more_blocks_than_the_protocol_allows_are_refused_quickly() -> None:
    raw = reply(blocks=[{"kind": "paragraph", "text": ""}] * (MAX_BLOCKS + 1), links=[])
    with pytest.raises(ProtocolViolation, match="more items"):
        parse_reply(raw, max_items=10)
    assert refusal_cost(raw, 10) < 3


def inspected(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "protocol": PROTOCOL_VERSION,
        "status": "ok",
        "operation": "inspect",
        "format": "pdf",
        "metadata": {"title": "Report"},
        "counts": {"pages": 3},
        "image": None,
        "encrypted": False,
        "repaired": False,
        "attachments": [],
    }
    value.update(overrides)
    return value


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 24


def test_inspect_reply_round_trip() -> None:
    frame = encode_reply(inspected(attachments=[{"name": "thumb", "media_type": "image/png", "size": len(PNG)}]), [PNG])
    result = parse_frame(frame, max_items=100)
    assert isinstance(result, Inspected)
    assert (result.format, result.metadata, result.counts, result.encrypted) == (
        "pdf",
        {"title": "Report"},
        {"pages": 3},
        False,
    )
    assert result.attachments == (Attachment("thumb", "image/png", PNG),)


def test_a_document_reply_round_trips_in_a_frame() -> None:
    assert isinstance(parse_frame(encode_reply(document(), []), max_items=100), Document)


def test_an_image_inspection_is_accepted() -> None:
    image = {"width": 640, "height": 480, "mode": "RGB", "dpi_x": 72.0, "dpi_y": 72.0}
    result = parse_frame(encode_reply(inspected(format="png", counts={"frames": 1}, image=image), []), max_items=100)
    assert isinstance(result, Inspected)
    assert result.image == image


def test_unknown_operation_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(inspected(operation="execute"), []), max_items=100)


def test_unknown_count_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(inspected(counts={"bytes": 3}), []), max_items=100)


def test_attachment_sizes_must_sum_to_the_rest_of_the_frame() -> None:
    declared = [{"name": "thumb", "media_type": "image/png", "size": len(PNG)}]
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(inspected(attachments=declared), [PNG + b"extra"]), max_items=100)
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(inspected(attachments=declared), [PNG[:-1]]), max_items=100)


def test_bytes_after_a_document_reply_are_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(document(), [PNG]), max_items=100)


def test_attachment_media_type_outside_the_list_is_refused() -> None:
    declared = [{"name": "page", "media_type": "application/pdf", "size": 8}]
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(inspected(attachments=declared), [b"%PDF-1.7"]), max_items=100)


def test_attachment_signature_mismatch_is_refused() -> None:
    declared = [{"name": "thumb", "media_type": "image/png", "size": len(JPEG)}]
    with pytest.raises(ProtocolViolation):
        parse_frame(encode_reply(inspected(attachments=declared), [JPEG]), max_items=100)


def test_a_frame_shorter_than_its_header_is_refused() -> None:
    with pytest.raises(ProtocolViolation):
        parse_frame(b"\x00\x00\x10\x00{}", max_items=100)


def test_a_request_carries_its_operation_and_selection() -> None:
    frame = encode_request({"operation": "inspect", "selection": {"pages": [1, 2]}}, b"%PDF-")
    header, body = decode_request(io.BytesIO(frame), 4096, 1024)
    assert (header["operation"], header["selection"], body) == ("inspect", {"pages": [1, 2]}, b"%PDF-")


def test_the_repaired_flag_is_carried() -> None:
    result = parse_frame(encode_reply(inspected(repaired=True), []), max_items=100)
    assert isinstance(result, Inspected)
    assert result.repaired is True


@pytest.mark.parametrize("name", ["../thumb", "pages/1", "thumb\\1", ".hidden", "a b"])
def test_an_attachment_name_must_be_a_plain_name(name: str) -> None:
    frame = encode_reply(inspected(attachments=[{"name": name, "media_type": "image/png", "size": len(PNG)}]), [PNG])
    with pytest.raises(ProtocolViolation):
        parse_frame(frame, max_items=100)
