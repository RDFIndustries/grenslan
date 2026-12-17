"""An upload's label: a plain name for display, never a path, and the text formats its extension may name."""

from __future__ import annotations

import pytest

from grenslan.service.uploads import declared_media_type, sanitize_label

pytestmark = pytest.mark.gate("D-G06")


def test_label_is_a_plain_name() -> None:
    assert sanitize_label("../../etc/passwd.csv") == "passwd.csv"
    assert sanitize_label("a\u202eb\x00.md") == "ab.md"
    assert sanitize_label("C:\\x\\y.tsv") == "y.tsv"
    assert sanitize_label("notes\u2066.txt\u2069") == "notes.txt"
    assert sanitize_label("  report.csv  ") == "report.csv"
    assert sanitize_label("") is None
    assert sanitize_label("dir/") is None
    assert sanitize_label("..") is None
    assert sanitize_label("\x00\x01") is None
    long = sanitize_label("a" * 300 + ".csv")
    assert long is not None
    assert len(long) == 255
    assert long.endswith(".csv")
    assert declared_media_type(long) == ("text/csv", True)
    assert sanitize_label("a\u2028b\u2029c.csv") == "abc.csv"
    assert sanitize_label("x\ue000\U000e0001y.md") == "xy.md"
    assert sanitize_label("\u0378.csv") == ".csv"


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("notes.MD", ("text/markdown", True)),
        ("readme.markdown", ("text/markdown", True)),
        ("data.csv", ("text/csv", True)),
        ("data.tsv", ("text/tab-separated-values", True)),
        ("data.tab", ("text/tab-separated-values", True)),
        ("page.html", ("text/plain", False)),
        ("notes.txt", ("text/plain", False)),
        ("noextension", ("text/plain", False)),
        (None, ("text/plain", False)),
    ],
)
def test_declared_media_type(label: str | None, expected: tuple[str, bool]) -> None:
    assert declared_media_type(label) == expected
