"""The cleaned name and media type a downloaded file is published under."""

from __future__ import annotations

import pytest

from grenslan.providers.downloads import clean_filename, download_media_type


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("a\\b\\c.txt", "c.txt"),
        ("bad\x00\x1fname.csv", "badname.csv"),
        ("", None),
        (".", None),
        ("..", None),
        (None, None),
        ("invoice\u202efdp.exe", "invoicefdp.exe"),
        ("a\u2028b", "ab"),
        ("a\u2029b", "ab"),
        ("x\ufeff.pdf", "x.pdf"),
        ("x\ue000.pdf", "x.pdf"),
        ("x\ud800.pdf", "x.pdf"),
        ("...", None),
        (" . . ", None),
        # The name is display metadata only and never a path, so a reserved
        # Windows device name is published as it is.
        ("CON", "CON"),
    ],
)
def test_filenames_are_cleaned(name: str | None, expected: str | None) -> None:
    assert clean_filename(name) == expected


def test_a_long_name_is_cut_on_a_character_boundary_and_keeps_its_extension() -> None:
    cleaned = clean_filename("é" * 10_000 + ".pdf")
    assert cleaned is not None
    assert len(cleaned.encode()) <= 255
    assert cleaned == "é" * 125 + ".pdf"


def test_a_long_name_full_of_control_characters_is_cleaned_and_cut() -> None:
    cleaned = clean_filename("a\x00\u202e\ufeff\u2028" * 2_000 + ".csv")
    assert cleaned == "a" * 251 + ".csv"


def test_a_long_name_with_a_long_extension_is_cut_whole() -> None:
    cleaned = clean_filename("n" * 10_000 + "." + "x" * 40)
    assert cleaned is not None
    assert len(cleaned.encode()) == 255
    assert cleaned == "n" * 255


def test_a_long_name_without_an_extension_is_cut() -> None:
    cleaned = clean_filename("日" * 1000)
    assert cleaned == "日" * 85


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("text/csv; charset=utf-8", "text/csv"),
        (None, "application/octet-stream"),
        ("", "application/octet-stream"),
        ("garbage", "application/octet-stream"),
        ("text/", "application/octet-stream"),
        ("Application/PDF", "application/pdf"),
        ("a/" + "b" * 200, "application/octet-stream"),
        ("a" * 200 + "/b", "application/octet-stream"),
        ("a" * 127 + "/" + "b" * 127, "a" * 127 + "/" + "b" * 127),
    ],
)
def test_media_type_falls_back_to_octet_stream(content_type: str | None, expected: str) -> None:
    assert download_media_type(content_type) == expected
