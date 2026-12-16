"""JSON and XML in the parser worker: values and elements with their paths, and the hierarchy (gates E-G03, E-G08)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, Unsupported
from grenslan.extraction.replies import Block, Document, Node, parse_reply
from grenslan.extraction.structured import extract_json, extract_xml

pytestmark = pytest.mark.gate("E-G03")

PAGES = Path(__file__).with_name("pages")


def parsed(builder: DocumentBuilder, max_items: int = 100) -> Document:
    document = parse_reply(json.dumps(builder.reply()).encode(), max_items=max_items)
    assert isinstance(document, Document)
    return document


def json_document(text: str, max_depth: int = 100, max_items: int = 100) -> Document:
    builder = DocumentBuilder("json", output_bytes=1 << 22, max_items=max_items)
    extract_json(text, builder, max_depth)
    return parsed(builder, max_items)


def xml_document(data: bytes, max_depth: int = 100) -> Document:
    builder = DocumentBuilder("xml", output_bytes=1 << 22, max_items=100)
    extract_xml(data, builder, max_depth)
    return parsed(builder)


def test_golden_json_values_in_document_order() -> None:
    document = json_document((PAGES / "golden.json").read_text())
    assert document.blocks == (
        Block("value", '"USGS-01"', path="/station"),
        Block("value", '"2026-03-14"', path="/measured"),
        Block("value", "1.0", path="/sections/0/width"),
        Block("value", "0.4", path="/sections/0/depth"),
        Block("value", "0.3", path="/sections/0/velocity"),
        Block("value", "1.0", path="/sections/1/width"),
        Block("value", "0.8", path="/sections/1/depth"),
        Block("value", "0.55", path="/sections/1/velocity"),
        Block("value", "true", path="/a~1b"),
        Block("value", "null", path="/m~0n"),
        Block("value", '"Calm, clear water."', path="/notes"),
    )


def test_golden_json_hierarchy() -> None:
    document = json_document((PAGES / "golden.json").read_text())
    assert document.nodes == (
        Node("", "object", 6),
        Node("/sections", "array", 2),
        Node("/sections/0", "object", 3),
        Node("/sections/1", "object", 3),
    )


def test_a_bare_json_scalar_is_one_whole_block() -> None:
    document = json_document('"just a string"')
    assert document.blocks == (Block("value", '"just a string"'),)
    assert document.nodes == ()


def test_an_empty_array_has_a_node_and_no_blocks() -> None:
    document = json_document("[]")
    assert document.blocks == ()
    assert document.nodes == (Node("", "array", 0),)


def test_non_ascii_strings_are_kept() -> None:
    assert json_document('{"name": "Straße 漢字"}').blocks == (Block("value", '"Straße 漢字"', path="/name"),)


def test_nesting_beyond_the_limit_is_a_limit() -> None:
    with pytest.raises(LimitExceeded):
        json_document("[" * 50 + "]" * 50, max_depth=20)


def test_nesting_deeper_than_python_follows_is_a_limit() -> None:
    with pytest.raises(LimitExceeded):
        json_document("[" * 200_000 + "]" * 200_000, max_depth=1_000_000)


@pytest.mark.parametrize("text", ["{not json", '{"a": 1,}', "1" * 5000, "", '{"a": NaN, "b": "x"} trailing'])
def test_invalid_json_is_malformed(text: str) -> None:
    with pytest.raises(Malformed):
        json_document(text)


def test_more_containers_than_max_items_mark_the_listing() -> None:
    document = json_document(json.dumps([{"n": n} for n in range(10)]), max_items=5)
    assert len(document.nodes) == 5
    assert document.listing_truncated
    assert not document.truncated
    assert len(document.blocks) == 10


def test_golden_xml_elements_and_attributes() -> None:
    document = xml_document((PAGES / "golden.xml").read_bytes())
    assert [(block.kind, block.path, block.text) for block in document.blocks] == [
        ("element", "/feed[1]/title[1]", "Gauging stations"),
        ("attribute", "/feed[1]/entry[1]/@id", "s1"),
        ("element", "/feed[1]/entry[1]/title[1]", "USGS-01"),
        ("element", "/feed[1]/entry[1]/lat[1]", "45.52"),
        ("element", "/feed[1]/entry[1]/summary[1]", "Discharge cubic meters per second."),
        ("element", "/feed[1]/entry[1]/summary[1]/b[1]", "1.395"),
        ("attribute", "/feed[1]/entry[2]/@id", "s2"),
        ("element", "/feed[1]/entry[2]/title[1]", "USGS-02"),
        ("attribute", "/feed[1]/entry[2]/link[1]/@href", "https://example.test/usgs-02"),
    ]


def test_namespaced_xml_paths_use_local_names() -> None:
    document = xml_document(b'<a:r xmlns:a="urn:a" xmlns:b="urn:b"><b:x>1</b:x><a:x>2</a:x><x b:k="v">3</x></a:r>')
    assert [(block.path, block.text) for block in document.blocks] == [
        ("/r[1]/x[1]", "1"),
        ("/r[1]/x[2]", "2"),
        ("/r[1]/x[3]/@k", "v"),
        ("/r[1]/x[3]", "3"),
    ]


def test_golden_xml_hierarchy() -> None:
    document = xml_document((PAGES / "golden.xml").read_bytes())
    assert document.nodes[:3] == (
        Node("/feed[1]", "element", 3),
        Node("/feed[1]/entry[1]", "element", 3),
        Node("/feed[1]/entry[1]/summary[1]", "element", 1),
    )


@pytest.mark.parametrize("name", ["laughs.xml", "external-entity.xml"])
def test_document_type_declarations_are_refused(name: str) -> None:
    with pytest.raises(Unsupported, match="document type"):
        xml_document((PAGES / name).read_bytes())


def test_xml_nesting_beyond_the_limit_is_a_limit() -> None:
    with pytest.raises(LimitExceeded):
        xml_document(b"<a>" * 50 + b"</a>" * 50, max_depth=20)


@pytest.mark.parametrize("data", [b"<a><b></a>", b"", b"<a>&undefined;</a>", b"not xml"])
def test_invalid_xml_is_malformed(data: bytes) -> None:
    with pytest.raises(Malformed):
        xml_document(data)


def test_duplicate_json_keys_are_all_kept() -> None:
    document = json_document('{"a": 1, "a": 2, "b": {"c": 3, "c": 4}}')
    assert [(block.path, block.text) for block in document.blocks] == [
        ("/a", "1"),
        ("/a", "2"),
        ("/b/c", "3"),
        ("/b/c", "4"),
    ]
    assert document.nodes == (Node("", "object", 3), Node("/b", "object", 2))
    assert not document.truncated


def test_attributes_of_one_local_name_get_positions() -> None:
    document = xml_document(b'<r xmlns:a="urn:a" xmlns:b="urn:b"><x a:id="1" b:id="2" k="3"/></r>')
    assert [(block.path, block.text) for block in document.blocks] == [
        ("/r[1]/x[1]/@id[1]", "1"),
        ("/r[1]/x[1]/@id[2]", "2"),
        ("/r[1]/x[1]/@k", "3"),
    ]
