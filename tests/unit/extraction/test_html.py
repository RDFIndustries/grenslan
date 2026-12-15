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
from grenslan.extraction.html import extract_html
from grenslan.extraction.protocol import encode_request
from grenslan.extraction.replies import HtmlFacts, parse_reply

pytestmark = pytest.mark.gate("E-G03")

PAGES = Path(__file__).with_name("pages")


def golden() -> bytes:
    return (PAGES / "golden-article.html").read_bytes()


def test_golden_article_headings_links_metadata() -> None:
    facts = parse_reply(json.dumps(extract_html(golden(), max_items=100)).encode(), max_items=100)
    assert isinstance(facts, HtmlFacts)
    assert facts.title == "Measuring River Flow"
    assert facts.author == "Dana Okafor"
    assert facts.date == "2026-03-14"
    assert facts.language == "en"
    assert facts.site_name == "Field Notes"
    assert facts.description == "How field teams measure river discharge with current meters."
    assert facts.headings == ((1, "Measuring River Flow"), (2, "The velocity-area method"), (2, "Worked example"))
    assert facts.links == (
        ("https://example.test/standards/iso-748", "ISO 748 standard"),
        ("/notes/discharge-examples", "discharge examples"),
    )
    assert facts.text_chars > 500


def test_navigation_and_footer_links_are_not_content() -> None:
    facts = parse_reply(json.dumps(extract_html(golden(), max_items=100)).encode(), max_items=100)
    assert isinstance(facts, HtmlFacts)
    urls = [url for url, _ in facts.links]
    assert "/privacy" not in urls
    assert "/about" not in urls


@pytest.mark.parametrize("page", [b"", b"<html><body></body></html>", b"\x00\x01\x02"])
def test_empty_page_is_unsupported(page: bytes) -> None:
    assert extract_html(page, max_items=100) == {
        "protocol": 1,
        "status": "error",
        "code": "unsupported",
        "message": "no extractable content",
    }


def test_latin1_page_without_charset_is_extracted() -> None:
    text = "Café society met in the Straße every evening to discuss the measurement of rivers. " * 5
    page = f"<html><body><article><h1>Résumé</h1><p>{text}</p></article></body></html>".encode("latin-1")
    facts = parse_reply(json.dumps(extract_html(page, max_items=100)).encode(), max_items=100)
    assert isinstance(facts, HtmlFacts)
    assert facts.headings == ((1, "Résumé"),)


def test_items_are_bounded() -> None:
    links = "".join(
        f'<p>Paragraph {n} cites <a href="https://e.test/{n}">source {n}</a> at length.</p>' for n in range(50)
    )
    page = f"<html><body><article><h1>Many</h1>{links}</article></body></html>".encode()
    reply = extract_html(page, max_items=10)
    assert len(reply["links"]) == 10  # type: ignore[arg-type]
    facts = parse_reply(json.dumps(reply).encode(), max_items=10)
    assert isinstance(facts, HtmlFacts)
    assert facts.truncated


def test_a_cut_heading_marks_the_reply_truncated() -> None:
    page = f"<html><body><article><h1>{'Long ' * 400}</h1><p>{'Body text. ' * 40}</p></article></body></html>"
    reply = extract_html(page.encode(), max_items=10)
    assert reply["truncated"] is True


def test_the_golden_article_is_not_truncated() -> None:
    assert extract_html(golden(), max_items=100)["truncated"] is False


def test_overlong_strings_are_cut_to_the_protocol_bounds() -> None:
    title = "T" * 5000
    body = f"<article><h1>{'H' * 3000}</h1><p>{'word ' * 200}</p></article>"
    page = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    reply = extract_html(page.encode(), max_items=10)
    assert isinstance(parse_reply(json.dumps(reply).encode(), max_items=10), HtmlFacts)


def test_control_characters_never_reach_the_reply() -> None:
    page = (
        b"<html><body><article><h1>A\x01B</h1><p>"
        + b"text \x0b with \x1f controls. " * 20
        + b"</p></article></body></html>"
    )
    reply = extract_html(page, max_items=10)
    assert isinstance(parse_reply(json.dumps(reply).encode(), max_items=10), HtmlFacts)


def test_host_main_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    header = {"format": "html", "max_items": 100, "max_recursion": 2000}
    stdin = io.BytesIO(encode_request(header, golden()))
    stdout = io.BytesIO()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(stdin))
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(stdout))
    assert host.main(max_body=1 << 20) == 0
    facts = parse_reply(stdout.getvalue(), max_items=100)
    assert isinstance(facts, HtmlFacts)
    assert facts.title == "Measuring River Flow"


def test_host_with_a_low_nesting_limit_still_extracts_html(monkeypatch: pytest.MonkeyPatch) -> None:
    """max_recursion bounds content nesting for the structured formats; it is not Python's own stack limit."""
    header = {"format": "html", "max_items": 100, "max_recursion": 16}
    limits: list[int] = []
    monkeypatch.setattr("sys.setrecursionlimit", limits.append)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(encode_request(header, golden()))))
    stdout = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(stdout))
    assert host.main(max_body=1 << 20) == 0
    assert isinstance(parse_reply(stdout.getvalue(), max_items=100), HtmlFacts)
    assert limits == []


def test_host_refuses_an_unknown_format(monkeypatch: pytest.MonkeyPatch) -> None:
    stdin = io.BytesIO(encode_request({"format": "pdf", "max_items": 10, "max_recursion": 2000}, b"%PDF-1.7"))
    stdout = io.BytesIO()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(stdin))
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(stdout))
    assert host.main(max_body=1 << 20) == 0
    assert json.loads(stdout.getvalue())["code"] == "unsupported"


def test_the_host_does_not_import_the_reply_validator() -> None:
    """The worker starts for every extraction, so it must not pay for jsonschema, which only the service uses."""
    probe = "import sys, grenslan.extraction.host; print('jsonschema' in sys.modules)"
    result = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True)  # noqa: S603
    assert result.stdout.strip() == "False"


def test_bidirectional_and_c1_controls_in_a_page_are_removed_not_refused() -> None:
    heading = "Report ‮evil‬ \u0085 ⁦isolated⁩"
    page = f"<html><body><article><h1>{heading}</h1><p>{'Body text. ' * 40}</p></article></body></html>"
    facts = parse_reply(json.dumps(extract_html(page.encode(), max_items=10)).encode(), max_items=10)
    assert isinstance(facts, HtmlFacts)
    assert all(not ("⁦" <= char <= "⁩" or "‪" <= char <= "‮") for _, text in facts.headings for char in text)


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
    reply = extract_html(page, max_items=10)
    facts = parse_reply(json.dumps(reply).encode(), max_items=10)
    assert isinstance(facts, HtmlFacts)
    assert facts.title == "Menu"
    assert facts.text_chars > 100
