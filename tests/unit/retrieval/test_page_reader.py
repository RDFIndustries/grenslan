"""The static page reader: text and labelled links read from markup without running it (TC-018 Links)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from jsonschema import FormatChecker

from grenslan.retrieval.page_reader import FoundLink, PageReading, is_readable, read_page

PAGES = Path(__file__).parent / "traversal_pages"


URI = FormatChecker()


def read(name: str, url: str, *, max_links: int = 2000) -> PageReading:
    return read_page((PAGES / name).read_bytes(), page_url=url, cut=False, max_links=max_links)


def labelled(reading: PageReading, label: str) -> list[str]:
    return [link.url for link in reading.links if link.label == label]


def label_of(reading: PageReading, url: str) -> str:
    return next(link.label for link in reading.links if link.url == url)


def test_docusaurus_next_inside_nav_is_next_and_sidebar_is_clutter() -> None:
    reading = read("docs_chain.html", "https://docs.example/docs/installation/agent-harness")
    assert labelled(reading, "next") == ["https://docs.example/docs/installation/agent"]
    assert label_of(reading, "https://docs.example/docs/intro") == "clutter"
    assert label_of(reading, "https://docs.example/docs/installation/") == "clutter"
    assert labelled(reading, "content") == ["https://docs.example/docs/config/router"]


def test_rel_next_in_head_wins_over_text_next() -> None:
    reading = read("forum_thread.html", "https://forum.example/forum/944-idle-surge?page=2")
    assert labelled(reading, "next") == ["https://forum.example/forum/944-idle-surge?page=3"]


def test_only_one_next_link_per_page() -> None:
    page = b"""<body><main><p><a href="/a">Next</a> <a href="/b">next page</a>
    <a href="/c" rel="next">c</a></p></main></body>"""
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=100)
    assert labelled(reading, "next") == ["https://site.example/c"]
    assert sorted(labelled(reading, "content")) == ["https://site.example/a", "https://site.example/b"]


def test_text_next_is_used_without_rel_or_container() -> None:
    page = b"""<body><article><p>Part one.</p><a href="/part-2">Older posts</a></article></body>"""
    reading = read_page(page, page_url="https://blog.example/", cut=False, max_links=100)
    assert labelled(reading, "next") == ["https://blog.example/part-2"]


def test_forum_ugc_links_are_content_and_sponsored_is_sponsored() -> None:
    reading = read("forum_thread.html", "https://forum.example/forum/944-idle-surge?page=2")
    assert label_of(reading, "https://tech.example/articles/iacv.htm") == "content"
    assert label_of(reading, "https://forum.example/forum/944-dme-relay") == "content"
    assert label_of(reading, "https://ads.example/click?id=9") == "sponsored"
    assert label_of(reading, "https://forum.example/login") == "clutter"


def test_article_inside_cluttered_main_is_the_content_region() -> None:
    reading = read("repo_readme.html", "https://code.example/org/project")
    assert labelled(reading, "content") == [
        "https://docs.example/docs/intro",
        "https://code.example/org/project/blob/main/CONTRIBUTING.md",
    ]
    assert label_of(reading, "https://code.example/org/project/tree/main/src") == "clutter"
    assert label_of(reading, "https://code.example/org/project/branches") == "clutter"


def test_pdf_links_are_documents_even_in_content() -> None:
    reading = read("category_index.html", "https://library.example/index.php/library-archery/")
    assert labelled(reading, "document") == [
        "https://library.example/library/an_essay_on_archery_1792.pdf",
        "https://library.example/library/archery_rules_1870.PDF",
    ]
    assert labelled(reading, "content") == ["https://library.example/index.php/main-category-index/"]
    pdf = next(link for link in reading.links if link.label == "document")
    assert pdf.anchor_text == "PDF 9 mb"
    repo = read("repo_readme.html", "https://code.example/org/project")
    assert labelled(repo, "document") == ["https://papers.example/paper.pdf"]


def test_body_without_landmarks_drops_nav_header_footer_aside() -> None:
    reading = read("plain_body.html", "https://parts.example/944/944tech_articles.htm")
    assert labelled(reading, "content") == [
        "https://parts.example/",
        "https://parts.example/944/idle_air_control.htm",
        "https://parts.example/944/dme_relay.htm",
    ]
    assert sorted(labelled(reading, "clutter")) == [
        "https://parts.example/about",
        "https://parts.example/cart",
        "https://parts.example/specials",
    ]


def test_share_intent_links_are_clutter() -> None:
    reading = read("forum_thread.html", "https://forum.example/forum/944-idle-surge?page=2")
    assert label_of(reading, "https://twitter.com/intent/tweet?url=x") == "clutter"


def test_text_is_the_content_region_only() -> None:
    reading = read("docs_chain.html", "https://docs.example/docs/installation/agent-harness")
    assert "Install the harness before the agent." in reading.text
    assert "Privacy" not in reading.text
    assert "Intro" not in reading.text
    plain = read("plain_body.html", "https://parts.example/944/944tech_articles.htm")
    assert "Idle air control valve" in plain.text
    assert "Specials" not in plain.text
    assert "tracker" not in plain.text


def test_canonical_is_resolved() -> None:
    reading = read("docs_chain.html", "https://docs.example/docs/installation/agent-harness/")
    assert reading.canonical == "https://docs.example/docs/installation/agent-harness"
    assert read("plain_body.html", "https://parts.example/").canonical is None


def test_link_urls_are_percent_encoded_as_a_browser_sends_them() -> None:
    page = (
        '<body><main><a href="/library-x_series 1/">s</a><a href="/caf\u00e9?q=a b">c</a>'
        '<a href="/already%20encoded/a%2Fb">e</a><a href="/w?x=&lt;y&gt;#frag ment">w</a></main></body>'
    ).encode()
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=100)
    assert [link.url for link in reading.links] == [
        "https://site.example/library-x_series%201/",
        "https://site.example/caf%C3%A9?q=a%20b",
        "https://site.example/already%20encoded/a%2Fb",
        "https://site.example/w?x=%3Cy%3E#frag%20ment",
    ]


def test_links_past_max_links_are_counted_as_omitted() -> None:
    page = b"<body><main>" + b"".join(b'<a href="/p%d">p</a>' % i for i in range(10)) + b"</main></body>"
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=4)
    assert len(reading.links) == 4
    assert reading.links_omitted == 6


def test_cut_read_reports_cut() -> None:
    page = b'<body><main><a href="/a">a</a><a href="/b'
    reading = read_page(page, page_url="https://site.example/", cut=True, max_links=100)
    assert reading.cut
    assert [link.url for link in reading.links] == ["https://site.example/a"]


def test_base_href_is_honoured_only_within_the_page_host() -> None:
    same = b'<head><base href="https://site.example/docs/"></head><body><main><a href="page">p</a></main></body>'
    assert [link.url for link in read_page(same, page_url="https://site.example/", cut=False, max_links=9).links] == [
        "https://site.example/docs/page"
    ]
    other = b'<head><base href="https://evil.example/"></head><body><main><a href="page">p</a></main></body>'
    assert [
        link.url for link in read_page(other, page_url="https://site.example/x/", cut=False, max_links=9).links
    ] == ["https://site.example/x/page"]


@pytest.mark.parametrize(
    "page",
    [
        b"<body><main><div><p><a href='/a'>unclosed",
        b"<div>" * 10000 + b"<a href='/deep'>deep</a>",
        b"<body><a href='/a\x00b'>nul</a><a href='java\tscript:alert(1)'>js</a><a href='  /spaced  '>s</a></body>",
        b"<a href='http://[::1'>bad host</a><a href='https://site.example:99999/'>bad port</a>",
        b"\xff\xfe<\x00a\x00",
        b"",
    ],
)
def test_malformed_markup_and_hrefs_never_raise(page: bytes) -> None:
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=100)
    assert isinstance(reading, PageReading)
    for link in reading.links:
        assert isinstance(link, FoundLink)
        assert link.url.startswith(("http://", "https://"))
        assert URI.conforms(link.url, "uri"), link.url


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/list?tags[]=a", "https://site.example/list?tags%5B%5D=a"),
        ("/items?page[number]=2", "https://site.example/items?page%5Bnumber%5D=2"),
        ("/100%", "https://site.example/100%25"),
        ("/a%zz/b%2", "https://site.example/a%25zz/b%252"),
        ("/doc#sec[2]", "https://site.example/doc#sec%5B2%5D"),
        ("http://[::1]:8080/x[1]", "http://[::1]:8080/x%5B1%5D"),
    ],
)
def test_every_link_url_is_a_valid_uri(href: str, expected: str) -> None:
    page = f'<body><main><a href="{href}">x</a></main></body>'.encode()
    (link,) = read_page(page, page_url="https://site.example/", cut=False, max_links=10).links
    assert link.url == expected
    assert URI.conforms(link.url, "uri")


def test_unclosed_list_items_and_paragraphs_keep_their_links_as_content() -> None:
    archive = b"<body><ul>" + b"".join(b"<LI><A HREF=msg%05d.html>Message %d</A>" % (n, n) for n in range(400))
    reading = read_page(archive + b"</ul></body>", page_url="https://lists.example/", cut=False, max_links=1000)
    assert len(labelled(reading, "content")) == 400
    paragraphs = b"<body>" + b"<p>Para " * 300 + b"<a href='/end'>End</a> tail text</body>"
    reading = read_page(paragraphs, page_url="https://site.example/", cut=False, max_links=10)
    assert labelled(reading, "content") == ["https://site.example/end"]
    assert "tail text" in reading.text


def test_deeply_nested_page_reads_about_as_fast_as_a_flat_one() -> None:
    unit = b"<b>x</b><a href='/a'>l</a> "
    count = 60_000
    flat = b"<body>" + unit * count + b"</body>"
    nested = b"<body>" + b"<div>" * 250 + unit * count + b"</body>"

    def timed(page: bytes) -> float:
        start = time.perf_counter()
        read_page(page, page_url="https://site.example/", cut=False, max_links=2000)
        return time.perf_counter() - start

    assert timed(nested) < 2 * timed(flat) + 0.5


def test_deep_nesting_treats_links_as_clutter() -> None:
    page = b"<body><main>" + b"<div>" * 300 + b"<a href='/deep'>deep</a></main></body>"
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=100)
    assert labelled(reading, "clutter") == ["https://site.example/deep"]


def test_script_and_template_contents_are_neither_text_nor_links() -> None:
    reading = read("plain_body.html", "https://parts.example/944/944tech_articles.htm")
    urls = [link.url for link in reading.links]
    assert "https://parts.example/hidden" not in urls
    assert "https://parts.example/templated" not in urls
    assert "templated" not in reading.text


def test_non_web_schemes_are_counted_not_reported() -> None:
    page = b"""<body><main><a href="mailto:a@b.example">m</a><a href="tel:1">t</a><a href="javascript:void(0)">j</a>
    <a href="#top">top</a><a href="data:text/html,x">d</a><a href="/ok#frag">ok</a></main></body>"""
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=100)
    # A same-page fragment is kept: the traversal recognizes it as the page already visited.
    assert [link.url for link in reading.links] == ["https://site.example/#top", "https://site.example/ok#frag"]
    assert reading.unsupported == 4


@pytest.mark.parametrize(
    ("media_type", "readable"),
    [
        ("text/html", True),
        ("application/xhtml+xml", True),
        (None, True),
        ("text/html; charset=utf-8", True),
        ("application/pdf", False),
        ("image/png", False),
    ],
)
def test_is_readable(media_type: str | None, readable: bool) -> None:
    assert is_readable(media_type) is readable


def test_script_elements_are_counted() -> None:
    reading = read_page(
        b"<script>a</script><p>x</p><script></script>", page_url="https://cars.example/", cut=False, max_links=10
    )
    assert reading.scripts == 2


def test_non_ascii_link_host_is_idna_encoded() -> None:
    page = '<body><main><a href="https://bücher.example/x y">b</a></main></body>'.encode()
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=10)
    assert [link.url for link in reading.links] == ["https://xn--bcher-kva.example/x%20y"]


def test_invalid_idna_link_host_is_counted_unsupported() -> None:
    long_label = "bü" + "x" * 70
    page = f'<body><main><a href="https://{long_label}.example/">b</a><a href="/ok">ok</a></main></body>'.encode()
    reading = read_page(page, page_url="https://site.example/", cut=False, max_links=10)
    assert [link.url for link in reading.links] == ["https://site.example/ok"]
    assert reading.unsupported == 1
