"""Text and labelled links read from a page's markup without running it (Tool Contract TC-018 Links).

``read_page`` parses HTML with the standard library's tolerant parser. It never executes anything, never
fetches anything and never raises on malformed input. Each link gets exactly one label:

1. ``next``: at most one per page, by ``rel="next"`` (on a link or in the head), then by a link inside a
   pagination container that says next, then by a link whose whole text is a next-page phrase;
2. ``document``: a URL whose path ends in a document extension;
3. ``sponsored``: ``rel`` contains ``sponsored``;
4. ``clutter``: the link's nearest region is navigation, a header, a footer or an aside, or it is a known
   share-intent link;
5. ``content``: any other link inside the content region (every ``article``, else ``main``, else the body);
   a link outside the content region is ``clutter``.

The text is the visible text of the same content region, without the clutter regions inside it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import quote, urljoin, urlsplit

from grenslan.retrieval.html_signals import decode_prefix

LinkLabel = Literal["next", "document", "sponsored", "clutter", "content"]

# The symbols are the single right angle quotation mark, the right guillemet and the rightwards arrow.
NEXT_TEXTS = frozenset(
    {
        "next",
        "next page",
        "next \u203a",
        "next \u00bb",
        "\u203a",
        "\u00bb",
        "\u2192",
        ">",
        "older posts",
        "older entries",
    }
)
PAGINATION_TOKENS = ("pagination", "pager", "paging")
DOCUMENT_EXTENSIONS = frozenset(
    {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf", "epub", "zip", "csv", "txt"}
)
# (host, path prefix) pairs of share-intent endpoints; a host matches itself and its subdomains.
SHARE_INTENTS = (
    ("twitter.com", "/intent/"),
    ("x.com", "/intent/"),
    ("facebook.com", "/sharer"),
    ("linkedin.com", "/sharing/"),
    ("linkedin.com", "/shareArticle"),
    ("reddit.com", "/submit"),
    ("pinterest.com", "/pin/create"),
    ("api.whatsapp.com", "/send"),
    ("wa.me", "/"),
    ("t.me", "/share"),
)

MAX_ANCHOR_CHARS = 512
# Past this many open elements, regions are no longer tracked and links count as clutter.
MAX_TRACKED_DEPTH = 256

_HIDDEN = frozenset({"script", "style", "noscript", "template"})
_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_BLOCK = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)
_CLUTTER_TAGS = frozenset({"nav", "header", "footer", "aside"})
_CLUTTER_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary"})
_WHITESPACE = re.compile(r"\s+")
# WHATWG URL parsing removes ASCII tab and newline anywhere and C0 controls and space at the ends.
_URL_TAB_NEWLINE = re.compile(r"[\t\n\r]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class FoundLink:
    """One link of a page: its absolute URL (fragment kept), its visible text and its label."""

    url: str
    anchor_text: str
    label: LinkLabel


@dataclass(frozen=True, slots=True)
class PageReading:
    """What a page's markup showed.

    ``links`` are in document order, at most ``max_links`` of them, with at most one labelled ``next``.
    ``links_omitted`` counts links past ``max_links``; links after a cut read are unknown, which ``cut``
    says. ``unsupported`` counts links whose URL is not an ``http`` or ``https`` URL that can be parsed.
    """

    text: str
    links: tuple[FoundLink, ...]
    canonical: str | None
    links_omitted: int
    cut: bool
    unsupported: int = 0


def is_readable(media_type: str | None) -> bool:
    """Whether a body of this media type is read as a page: HTML, XHTML or untyped."""
    if media_type is None:
        return True
    essence = media_type.split(";", 1)[0].strip().lower()
    return essence in ("", "text/html", "application/xhtml+xml", "unknown/unknown", "application/unknown")


@dataclass(slots=True)
class _Element:
    tag: str
    region: Literal["article", "main", "clutter"] | None
    pagination: bool
    hidden: bool


@dataclass(slots=True)
class _Link:
    url: str
    rel: frozenset[str]
    says_next: bool
    in_pagination: bool
    in_article: bool
    in_main: bool
    nearest_clutter: bool
    untracked: bool
    text: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Text:
    text: str
    in_article: bool
    in_main: bool
    nearest_clutter: bool


def _attribute(attrs: list[tuple[str, str | None]], name: str) -> str:
    for key, value in attrs:
        if key == name and value is not None:
            return value
    return ""


# Characters kept as they are when a link's URL is percent-encoded: RFC 3986 reserved and unreserved
# characters, and ``%`` so that existing escapes stay as written.
_URI_SAFE = ":/?#[]@!$&'()*+,;=-._~%"


def _http_url(raw: str, base: str) -> str | None:
    """The absolute ``http``/``https`` URL ``raw`` names against ``base``, or None."""
    cleaned = _URL_TAB_NEWLINE.sub("", raw).strip(
        "\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f"
        "\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d"
        "\x1e\x1f "
    )
    if _CONTROL.search(cleaned):
        return None
    try:
        url = urljoin(base, cleaned)
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    # As a browser sends it: characters a URI cannot hold (spaces, non-ASCII, quotes, angle brackets) are
    # percent-encoded as UTF-8; reserved characters and existing escapes are kept.
    return quote(url, safe=_URI_SAFE)


class _Reader(HTMLParser):
    def __init__(self, page_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.base = page_url
        self.base_set = False
        self.stack: list[_Element] = []
        self.untracked = 0
        self.in_head = False
        self.links: list[_Link] = []
        self.head_next: str | None = None
        self.canonical: str | None = None
        self.texts: list[_Text] = []
        self.unsupported = 0
        self.open_link: _Link | None = None

    # Region facts of the current position

    def _hidden(self) -> bool:
        return any(element.hidden for element in self.stack)

    def _nearest_clutter(self) -> bool:
        for element in reversed(self.stack):
            if element.region is not None:
                return element.region == "clutter"
        return False

    def _within(self, region: str) -> bool:
        return any(element.region == region for element in self.stack)

    def _break(self) -> None:
        if self.texts and self.texts[-1].text != " ":
            self.texts.append(_Text(" ", False, False, False))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "head":
            self.in_head = True
        elif tag == "body":
            self.in_head = False
        if tag == "base" and not self.base_set:
            self.base_set = True
            base = _http_url(_attribute(attrs, "href"), self.page_url)
            if base is not None and urlsplit(base).hostname == urlsplit(self.page_url).hostname:
                self.base = base
            return
        if tag == "link":
            rels = set(_attribute(attrs, "rel").lower().split())
            href = _attribute(attrs, "href")
            if "next" in rels and self.head_next is None:
                self.head_next = _http_url(href, self.base)
            if "canonical" in rels and self.canonical is None:
                self.canonical = _http_url(href, self.base)
            return
        if tag in _BLOCK:
            self._break()
        if tag == "a":
            self._start_link(attrs)
        if tag in _VOID:
            return
        if self.untracked or len(self.stack) >= MAX_TRACKED_DEPTH:
            self.untracked += 1
            return
        role = _attribute(attrs, "role").lower()
        region: Literal["article", "main", "clutter"] | None = None
        if tag == "article" or role == "article":
            region = "article"
        elif tag == "main" or role == "main":
            region = "main"
        elif tag in _CLUTTER_TAGS or role in _CLUTTER_ROLES:
            region = "clutter"
        marks = " ".join((_attribute(attrs, "aria-label"), role, _attribute(attrs, "class"))).lower()
        pagination = any(token in marks for token in PAGINATION_TOKENS)
        self.stack.append(_Element(tag, region, pagination, tag in _HIDDEN))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def _start_link(self, attrs: list[tuple[str, str | None]]) -> None:
        self.open_link = None
        if self._hidden() or self.in_head:
            return
        href = _attribute(attrs, "href")
        if not href and not any(key == "href" for key, _ in attrs):
            return
        url = _http_url(href, self.base)
        if url is None:
            self.unsupported += 1
            return
        rel = frozenset(_attribute(attrs, "rel").lower().split())
        marks = " ".join((_attribute(attrs, "aria-label"), _attribute(attrs, "class"))).lower()
        link = _Link(
            url=url,
            rel=rel,
            says_next="next" in marks,
            in_pagination=any(element.pagination for element in self.stack),
            in_article=self._within("article"),
            in_main=self._within("main"),
            nearest_clutter=self._nearest_clutter(),
            untracked=bool(self.untracked) or len(self.stack) >= MAX_TRACKED_DEPTH,
        )
        self.links.append(link)
        self.open_link = link

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False
        if tag == "a":
            self.open_link = None
        if tag in _BLOCK:
            self._break()
        if tag in _VOID:
            return
        if self.untracked:
            self.untracked -= 1
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if self.in_head or self._hidden():
            return
        if self.open_link is not None and len("".join(self.open_link.text)) < MAX_ANCHOR_CHARS * 2:
            self.open_link.text.append(data)
        if self.untracked:
            return
        self.texts.append(_Text(data, self._within("article"), self._within("main"), self._nearest_clutter()))


def _collapse(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def _share_intent(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return any(
        (host == domain or host.endswith("." + domain)) and parts.path.startswith(prefix)
        for domain, prefix in SHARE_INTENTS
    )


def _is_document(url: str) -> bool:
    path = urlsplit(url).path
    name = path.rsplit("/", 1)[-1]
    return "." in name and name.rsplit(".", 1)[1].lower() in DOCUMENT_EXTENSIONS


def read_page(data: bytes, *, page_url: str, cut: bool, max_links: int) -> PageReading:
    """Read ``data``, the page at ``page_url``, for its text and labelled links.

    ``cut`` says the bytes end at a read limit, so an unfinished trailing character or tag is left unread.
    """
    reader = _Reader(page_url)
    try:
        reader.feed(decode_prefix(data, complete=not cut))
        if not cut:
            reader.close()
    except AssertionError, ValueError, RecursionError:
        # The standard parser is tolerant; anything it still refuses ends the read with what was found.
        pass
    links = reader.links
    has_article = any(link.in_article for link in links) or any(text.in_article for text in reader.texts)
    has_main = any(link.in_main for link in links) or any(text.in_main for text in reader.texts)

    def in_region(in_article: bool, in_main: bool) -> bool:
        if has_article:
            return in_article
        if has_main:
            return in_main
        return True

    texts = [_collapse(link_text) for link_text in ("".join(link.text) for link in links)]
    next_index: int | None = None
    head_next = reader.head_next
    if head_next is None:
        for signal in (
            lambda link, text: "next" in link.rel,
            lambda link, text: (
                link.in_pagination and (link.says_next or "next" in link.rel or text.lower().startswith("next"))
            ),
            lambda link, text: text.lower() in NEXT_TEXTS,
        ):
            next_index = next((index for index, link in enumerate(links) if signal(link, texts[index])), None)
            if next_index is not None:
                break

    found: list[FoundLink] = []
    if head_next is not None:
        found.append(FoundLink(head_next, "", "next"))
    for index, link in enumerate(links):
        label: LinkLabel
        if index == next_index:
            label = "next"
        elif _is_document(link.url):
            label = "document"
        elif "sponsored" in link.rel:
            label = "sponsored"
        elif link.untracked or link.nearest_clutter or _share_intent(link.url):
            label = "clutter"
        elif in_region(link.in_article, link.in_main):
            label = "content"
        else:
            label = "clutter"
        found.append(FoundLink(link.url, texts[index][:MAX_ANCHOR_CHARS], label))

    kept = tuple(found[:max_links])
    text = _collapse(
        "".join(
            piece.text
            for piece in reader.texts
            if piece.text == " " or (not piece.nearest_clutter and in_region(piece.in_article, piece.in_main))
        )
    )
    return PageReading(
        text=text,
        links=kept,
        canonical=reader.canonical,
        links_omitted=len(found) - len(kept),
        cut=cut,
        unsupported=reader.unsupported,
    )
