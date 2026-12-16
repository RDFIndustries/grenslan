"""HTML extraction through Trafilatura, as the parser worker runs it (gate E-G03).

These tests call the extraction code in the test process to check what it
finds; the service itself only ever runs it inside the confined worker
(``tests/integration/extraction/test_worker.py``).
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from grenslan.extraction import host
from grenslan.extraction.document import DocumentBuilder, Unsupported
from grenslan.extraction.html import extract_html
from grenslan.extraction.protocol import MAX_BLOCK_CHARS, encode_request
from grenslan.extraction.replies import Block, Document, HostFailure, parse_frame, parse_reply

pytestmark = pytest.mark.gate("E-G03")


@pytest.fixture(autouse=True)
def undumpable_calls(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Record the host's non-dumpable call instead of making the test process itself non-dumpable.

    A non-dumpable process's ``/proc/self`` files belong to root, which would break later tests that write its
    ``uid_map`` to enter namespaces.
    """
    calls: list[None] = []
    monkeypatch.setattr(host, "make_undumpable", lambda: calls.append(None))
    return calls


PAGES = Path(__file__).with_name("pages")


def golden() -> bytes:
    return (PAGES / "golden-article.html").read_bytes()


def built(page: bytes, max_items: int = 100) -> DocumentBuilder:
    builder = DocumentBuilder("html", output_bytes=1 << 20, max_items=max_items)
    extract_html(page, builder)
    return builder


def document(page: bytes, max_items: int = 100) -> Document:
    parsed = parse_reply(json.dumps(built(page, max_items).reply()).encode(), max_items=max_items)
    assert isinstance(parsed, Document)
    return parsed


def test_golden_article_metadata() -> None:
    found = document(golden())
    assert found.metadata == {
        "title": "Measuring River Flow",
        "author": "Dana Okafor",
        "date": "2026-03-14",
        "language": "en",
        "site_name": "Field Notes",
        "description": "How field teams measure river discharge with current meters.",
    }


def test_golden_article_blocks_in_document_order() -> None:
    blocks = document(golden()).blocks
    assert [block.kind for block in blocks] == [
        "heading",
        "paragraph",
        "heading",
        "paragraph",
        "list_item",
        "list_item",
        "list_item",
        "heading",
        "paragraph",
        "table_row",
        "table_row",
        "table_row",
        "table_row",
        "table_row",
        "paragraph",
        "code",
        "paragraph",
    ]
    assert blocks[0] == Block("heading", "Measuring River Flow", level=1)
    assert blocks[2] == Block("heading", "The velocity-area method", level=2)
    assert blocks[4].text == "Measure the width of each section."
    assert blocks[9].text == "Section\tDepth (m)\tVelocity (m/s)"
    assert blocks[10].text == "1\t0.4\t0.30"
    assert blocks[15].text == "q = sum(width * depth * velocity for width, depth, velocity in sections)"


def test_golden_article_links_name_their_blocks() -> None:
    found = document(golden())
    assert [(link.url, link.text, link.block) for link in found.links] == [
        ("https://example.test/standards/iso-748", "ISO 748 standard", 4),
        ("/notes/discharge-examples", "discharge examples", 17),
    ]
    assert "ISO 748 standard" in found.blocks[3].text


def test_navigation_and_footer_links_are_not_content() -> None:
    urls = [link.url for link in document(golden()).links]
    assert "/privacy" not in urls
    assert "/about" not in urls


def test_nested_list_items_are_their_own_blocks() -> None:
    page = (
        b"<html><body><article><h1>Steps</h1><p>" + b"Some words of introduction. " * 10 + b"</p>"
        b"<ul><li>First<ul><li>Inner <a href='https://e.test/i'>link</a></li></ul></li><li>Second</li></ul>"
        b"</article></body></html>"
    )
    found = document(page)
    items = [block.text for block in found.blocks if block.kind == "list_item"]
    assert items == ["First", "Inner link", "Second"]
    inner = next(index for index, block in enumerate(found.blocks, 1) if block.text == "Inner link")
    assert [(link.url, link.block) for link in found.links] == [("https://e.test/i", inner)]


@pytest.mark.parametrize("page", [b"", b"<html><body></body></html>", b"\x00\x01\x02"])
def test_empty_page_is_unsupported(page: bytes) -> None:
    with pytest.raises(Unsupported, match="no extractable content"):
        built(page)


def test_latin1_page_without_charset_is_extracted() -> None:
    text = "Café society met in the Straße every evening to discuss the measurement of rivers. " * 5
    page = f"<html><body><article><h1>Résumé</h1><p>{text}</p></article></body></html>".encode("latin-1")
    assert document(page).blocks[0] == Block("heading", "Résumé", level=1)


def test_links_are_bounded() -> None:
    links = "".join(
        f'<p>Paragraph {n} cites <a href="https://e.test/{n}">source {n}</a> at length.</p>' for n in range(50)
    )
    page = f"<html><body><article><h1>Many</h1>{links}</article></body></html>".encode()
    found = document(page, max_items=10)
    assert len(found.links) == 10
    assert len(found.blocks) == 51
    assert found.listing_truncated
    assert not found.truncated


def test_a_cut_heading_marks_the_reply_truncated() -> None:
    heading = "Long " * (MAX_BLOCK_CHARS // 4)
    page = f"<html><body><article><h1>{heading}</h1><p>{'Body text. ' * 40}</p></article></body></html>"
    assert built(page.encode()).truncated is True


def test_the_golden_article_is_not_truncated() -> None:
    assert document(golden()).truncated is False


def test_overlong_metadata_is_cut_to_the_protocol_bounds() -> None:
    title = "T" * 5000
    body = f"<article><h1>{'H' * 3000}</h1><p>{'word ' * 200}</p></article>"
    page = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    found = document(page.encode())
    assert found.truncated
    assert len(found.metadata["title"]) == 2048


def test_control_characters_never_reach_the_reply() -> None:
    page = (
        b"<html><body><article><h1>A\x01B</h1><p>"
        + b"text \x0b with \x1f controls. " * 20
        + b"</p></article></body></html>"
    )
    assert document(page).blocks


def test_host_main_round_trip(monkeypatch: pytest.MonkeyPatch, undumpable_calls: list[None]) -> None:
    header = {"format": "html", "max_items": 100, "max_recursion": 2000, "max_output": 1 << 20}
    stdin = io.BytesIO(encode_request(header, golden()))
    stdout = io.BytesIO()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(stdin))
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(stdout))
    assert host.main(max_body=1 << 20) == 0
    found = parse_frame(stdout.getvalue(), max_items=100)
    assert isinstance(found, Document)
    assert found.metadata["title"] == "Measuring River Flow"
    assert undumpable_calls == [None]


def test_host_with_a_low_nesting_limit_still_extracts_html(monkeypatch: pytest.MonkeyPatch) -> None:
    """max_recursion bounds content nesting for the structured formats; it is not Python's own stack limit."""
    header = {"format": "html", "max_items": 100, "max_recursion": 16}
    limits: list[int] = []
    monkeypatch.setattr("sys.setrecursionlimit", limits.append)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(encode_request(header, golden()))))
    stdout = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(stdout))
    assert host.main(max_body=1 << 20) == 0
    assert isinstance(parse_frame(stdout.getvalue(), max_items=100), Document)
    assert limits == []


def test_host_refuses_an_unknown_format(monkeypatch: pytest.MonkeyPatch) -> None:
    stdin = io.BytesIO(encode_request({"format": "pdf", "max_items": 10, "max_recursion": 2000}, b"%PDF-1.7"))
    stdout = io.BytesIO()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(stdin))
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(stdout))
    assert host.main(max_body=1 << 20) == 0
    found = parse_frame(stdout.getvalue(), max_items=10)
    assert isinstance(found, HostFailure)
    assert found.code == "unsupported"


def test_the_host_does_not_import_the_reply_validator() -> None:
    """The worker starts for every extraction, so it must not pay for jsonschema, which only the service uses."""
    probe = "import sys, grenslan.extraction.host; print('jsonschema' in sys.modules)"
    result = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True)  # noqa: S603
    assert result.stdout.strip() == "False"


def test_bidirectional_and_c1_controls_in_a_page_are_removed_not_refused() -> None:
    heading = "Report ‮evil‬ \u0085 ⁦isolated⁩"
    page = f"<html><body><article><h1>{heading}</h1><p>{'Body text. ' * 40}</p></article></body></html>"
    found = document(page.encode())
    assert all(not ("⁦" <= char <= "⁩" or "‪" <= char <= "‮") for block in found.blocks for char in block.text)


@pytest.mark.parametrize(
    "body",
    [
        "Caf\xe9 cr\xe8me and na\xefve r\xe9sum\xe9s, described at length. ".encode("latin-1") * 20,
        b"Broken \xff\xfe\xc3 sequences \xed\xa0\x80 in the middle of text. " * 20,
    ],
    ids=["latin-1 bytes", "invalid sequences"],
)
def test_a_page_whose_bytes_contradict_its_declared_charset_is_extracted(body: bytes) -> None:
    page = b'<html><head><meta charset="utf-8"><title>Menu</title></head><body><article><h1>Menu</h1><p>'
    page += body + b"</p></article></body></html>"
    found = document(page)
    assert found.metadata["title"] == "Menu"
    assert sum(len(block.text) for block in found.blocks if block.kind == "paragraph") > 100


def test_canonical_url_is_reported() -> None:
    page = (
        b'<html><head><title>T</title><link rel="canonical" href="https://origin.example/story"></head>'
        b"<body><article><p>" + b"Words of the story. " * 20 + b"</p></article></body></html>"
    )
    assert document(page).metadata["canonical_url"] == "https://origin.example/story"


def test_the_host_reports_unconfinable_with_the_launchers_status() -> None:
    from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

    assert host.CONFINEMENT_UNAVAILABLE == NAMESPACE_UNAVAILABLE


def test_the_host_makes_itself_undumpable_before_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise OSError(1, "refused")

    monkeypatch.setattr(host, "make_undumpable", refuse)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"")))
    assert host.main(max_body=1 << 20) == host.CONFINEMENT_UNAVAILABLE
