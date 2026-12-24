"""Script and visible-text signals from the start of an HTML document."""

from __future__ import annotations

from grenslan.retrieval.html_signals import inspect_html

SHELL = (
    b'<html><head><script src="a.js"></script><script src="b.js"></script></head>'
    b'<body><div id="root"></div></body></html>'
)


def test_script_shell_counts_scripts_and_little_text() -> None:
    signals = inspect_html(SHELL, limit=len(SHELL))
    assert signals.script_elements == 2
    assert signals.visible_text_chars == 0
    assert signals.inspected_bytes == len(SHELL)
    assert signals.cut is False


def test_server_rendered_page_has_text() -> None:
    page = b"<html><body><h1>Title</h1>  <p>Some   body\n text</p></body></html>"
    signals = inspect_html(page, limit=1000)
    assert signals.visible_text_chars == len("Title Some body text")
    assert signals.script_elements == 0


def test_noscript_text_not_counted() -> None:
    page = (
        b"<body><noscript>Enable JavaScript to view this page</noscript><style>p{}</style>"
        b"<template>hidden</template><script>var x = 1;</script></body>"
    )
    signals = inspect_html(page, limit=1000)
    assert signals.visible_text_chars == 0
    assert signals.script_elements == 1


def test_cut_reported_beyond_limit() -> None:
    head = b"<html><body><p>hi</p>"
    page = head + b"<script></script>" * 5
    signals = inspect_html(page, limit=len(head))
    assert signals.cut is True
    assert signals.script_elements == 0
    assert signals.inspected_bytes == len(head)


def test_text_beyond_limit_is_not_counted() -> None:
    page = b"<body>" + b"x" * 100
    signals = inspect_html(page, limit=10)
    assert signals.cut is True
    assert signals.visible_text_chars == 4


def test_invalid_utf8_does_not_raise() -> None:
    signals = inspect_html(b"<body><p>ok \xff\xfe\x80 end</p><script>\xff</script>", limit=1000)
    assert signals.script_elements == 1
    assert signals.visible_text_chars > 0
    assert signals.cut is False


def test_bogus_declared_charset_falls_back_to_utf8() -> None:
    page = '<meta charset="nope"><body>café</body>'.encode()
    signals = inspect_html(page, limit=1000)
    assert signals.visible_text_chars == 4


def test_declared_charset_is_used_when_valid() -> None:
    page = '<meta charset="latin-1"><body>café</body>'.encode("latin-1")
    assert inspect_html(page, limit=1000).visible_text_chars == 4


def test_cut_mid_tag_does_not_raise() -> None:
    page = b"<body><p>hello</p><script src="
    signals = inspect_html(page, limit=len(page) - 3)
    assert signals.cut is True
    assert signals.visible_text_chars == 5


def test_cut_mid_multibyte_character_is_not_counted_as_text() -> None:
    page = "<body>ab€d".encode()
    cut_inside_euro = page.index("€".encode()) + 1
    signals = inspect_html(page, limit=cut_inside_euro)
    assert signals.cut is True
    assert signals.visible_text_chars == 2


def test_empty_and_zero_limit_inputs() -> None:
    assert inspect_html(b"", limit=10).cut is False
    zero = inspect_html(b"<body>text", limit=0)
    assert (zero.inspected_bytes, zero.cut, zero.visible_text_chars) == (0, True, 0)
