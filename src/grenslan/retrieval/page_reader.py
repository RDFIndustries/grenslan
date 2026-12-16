"""Text and labeled links read from a page's markup without running it (Tool Contract TC-018 Links).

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

from jsonschema import FormatChecker

from grenslan.network.policy import DestinationDenied, normalize_host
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
# How far down the open elements an implied end tag looks for the element it closes.
_IMPLIED_END_REACH = 32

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
# HTML's implied end tags: a start tag of the key closes the nearest open element named in the first set,
# unless an element of the second set is open nearer to it (WHATWG HTML, "in body" insertion mode).
_LIST_SCOPE = frozenset({"ul", "ol", "menu", "table", "td", "th", "button", "template"})
_IMPLIED_ENDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "li": (frozenset({"li"}), _LIST_SCOPE),
    "dt": (frozenset({"dt", "dd"}), frozenset({"dl", "table", "td", "th", "button", "template"})),
    "dd": (frozenset({"dt", "dd"}), frozenset({"dl", "table", "td", "th", "button", "template"})),
    "tr": (frozenset({"tr", "td", "th"}), frozenset({"table", "tbody", "thead", "tfoot", "template"})),
    "td": (frozenset({"td", "th"}), frozenset({"tr", "table", "template"})),
    "th": (frozenset({"td", "th"}), frozenset({"tr", "table", "template"})),
    "option": (frozenset({"option"}), frozenset({"select", "datalist", "optgroup", "template"})),
}
# Start tags that close an open ``p`` in button scope.
_CLOSES_P = frozenset(
    {
        "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "fieldset", "figcaption", "figure",
        "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "menu", "nav", "ol", "p",
        "pre", "section", "table", "ul",
    }
)  # fmt: skip
_P = frozenset({"p"})
_P_SCOPE = frozenset({"button", "table", "td", "th", "caption", "html", "template", "object", "marquee", "applet"})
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

    ``links`` are in document order, at most ``max_links`` of them, with at most one labeled ``next``.
    ``links_omitted`` counts links past ``max_links``; links after a cut read are unknown, which ``cut``
    says. ``unsupported`` counts links whose URL is not an ``http`` or ``https`` URL that can be parsed.
    ``scripts`` counts the page's ``script`` elements.
    """

    text: str
    links: tuple[FoundLink, ...]
    canonical: str | None
    links_omitted: int
    cut: bool
    unsupported: int = 0
    scripts: int = 0


def is_readable(media_type: str | None) -> bool:
    """Whether a body of this media type is read as a page: HTML, XHTML or untyped."""
    if media_type is None:
        return True
    essence = media_type.split(";", 1)[0].strip().lower()
    return essence in ("", "text/html", "application/xhtml+xml", "unknown/unknown", "application/unknown")


Region = Literal["article", "main", "clutter"]


@dataclass(slots=True)
class _Element:
    tag: str
    region: Region | None
    # The region of this element or its nearest ancestor that has one.
    nearest: Region | None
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
    text_chars: int = 0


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
_BARE_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_URI = FormatChecker()


def _as_uri(url: str) -> str | None:
    """``url`` as a browser sends it, or None when it still is not an RFC 3986 URI.

    Characters a URI cannot hold (spaces, non-ASCII, quotes, angle brackets) are percent-encoded as UTF-8, as
    are a ``%`` that starts no escape and square brackets outside an IP-literal host; reserved characters and
    existing escapes are kept.
    """
    encoded = _BARE_PERCENT.sub("%25", quote(url, safe=_URI_SAFE))
    start = encoded.index("//") + 2
    end = min((index for index in (encoded.find(mark, start) for mark in "/?#") if index >= 0), default=len(encoded))
    encoded = encoded[:end] + encoded[end:].replace("[", "%5B").replace("]", "%5D")
    return encoded if _URI.conforms(encoded, "uri") else None


as_uri = _as_uri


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
    if not parts.hostname.isascii():
        # A browser sends a non-ASCII host name in its IDNA form, never percent-encoded.
        try:
            host = normalize_host(parts.hostname)
        except DestinationDenied:
            return None
        userinfo = parts.netloc.rpartition("@")[0]
        port = f":{parts.port}" if parts.port is not None else ""
        netloc = f"{userinfo}@{host}{port}" if userinfo else f"{host}{port}"
        url = parts._replace(netloc=netloc).geturl()
    return _as_uri(url)


class _Reader(HTMLParser):
    """Collects text and links in one pass. Every callback does constant work apart from bounded searches:
    region facts are counted as elements open and close, so deep nesting never makes reading slower."""

    def __init__(self, page_url: str, max_links: int) -> None:
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.max_links = max_links
        self.links_omitted = 0
        self.scripts = 0
        self.hidden_open = 0
        self.article_open = 0
        self.main_open = 0
        self.pagination_open = 0
        self.open_tags: dict[str, int] = {}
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
        return self.hidden_open > 0

    def _nearest_clutter(self) -> bool:
        return bool(self.stack) and self.stack[-1].nearest == "clutter"

    def _within(self, region: Region) -> bool:
        return (self.article_open if region == "article" else self.main_open) > 0

    def _push(self, element: _Element) -> None:
        self.stack.append(element)
        self.open_tags[element.tag] = self.open_tags.get(element.tag, 0) + 1
        self.hidden_open += element.hidden
        self.article_open += element.region == "article"
        self.main_open += element.region == "main"
        self.pagination_open += element.pagination

    def _pop_to(self, index: int) -> None:
        for element in self.stack[index:]:
            self.open_tags[element.tag] -= 1
            self.hidden_open -= element.hidden
            self.article_open -= element.region == "article"
            self.main_open -= element.region == "main"
            self.pagination_open -= element.pagination
        del self.stack[index:]

    def _close_nearest(self, names: frozenset[str], scope: frozenset[str]) -> None:
        """Close the nearest open element named in ``names``, unless one in ``scope`` is open nearer to it."""
        if not any(self.open_tags.get(name) for name in names):
            return
        lowest = max(0, len(self.stack) - _IMPLIED_END_REACH)
        for index in range(len(self.stack) - 1, lowest - 1, -1):
            tag = self.stack[index].tag
            if tag in names:
                self._pop_to(index)
                return
            if tag in scope:
                return

    def _implied_ends(self, tag: str) -> None:
        if tag in _CLOSES_P:
            self._close_nearest(_P, _P_SCOPE)
        implied = _IMPLIED_ENDS.get(tag)
        if implied is not None:
            self._close_nearest(*implied)

    def _break(self) -> None:
        if self.texts and self.texts[-1].text != " ":
            self.texts.append(_Text(" ", False, False, False))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.scripts += 1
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
        if not self.untracked:
            self._implied_ends(tag)
        if self.untracked or len(self.stack) >= MAX_TRACKED_DEPTH:
            self.untracked += 1
            return
        role = _attribute(attrs, "role").lower()
        region: Region | None = None
        if tag == "article" or role == "article":
            region = "article"
        elif tag == "main" or role == "main":
            region = "main"
        elif tag in _CLUTTER_TAGS or role in _CLUTTER_ROLES:
            region = "clutter"
        marks = " ".join((_attribute(attrs, "aria-label"), role, _attribute(attrs, "class"))).lower()
        pagination = any(token in marks for token in PAGINATION_TOKENS)
        nearest = region if region is not None else (self.stack[-1].nearest if self.stack else None)
        self._push(_Element(tag, region, nearest, pagination, tag in _HIDDEN))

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
        if len(self.links) >= self.max_links:
            self.links_omitted += 1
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
            in_pagination=self.pagination_open > 0,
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
        if not self.open_tags.get(tag):
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                self._pop_to(index)
                return

    def handle_data(self, data: str) -> None:
        if self.in_head or self._hidden():
            return
        if self.open_link is not None and self.open_link.text_chars < MAX_ANCHOR_CHARS * 2:
            self.open_link.text.append(data)
            self.open_link.text_chars += len(data)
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
    """Read ``data``, the page at ``page_url``, for its text and labeled links.

    ``cut`` says the bytes end at a read limit, so an unfinished trailing character or tag is left unread.
    """
    reader = _Reader(page_url, max_links)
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
        links_omitted=reader.links_omitted + len(found) - len(kept),
        cut=cut,
        unsupported=reader.unsupported,
        scripts=reader.scripts,
    )
