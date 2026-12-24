"""What image inspection reports beyond size: orientation, transparency, color space and embedded metadata."""

from __future__ import annotations

import image_fixtures as fx

from grenslan.extraction.image import inspect_image


def _names(facts: dict[str, object]) -> dict[str, str]:
    return {item["name"]: item["value"] for item in facts["metadata"]}  # type: ignore[attr-defined]


def test_exif_gps_and_orientation_are_reported() -> None:
    facts = inspect_image(fx.jpeg_with_exif(orientation=6, gps=(45.5, -122.6)), 50_000_000)["image"]
    assert isinstance(facts, dict)
    assert facts["orientation"] == "rotate-90"
    names = _names(facts)
    assert "GPSLatitude" in names
    assert names["GPSLatitudeRef"] == "N"
    assert names["GPSLongitudeRef"] == "W"
    assert names["Orientation"] == "6"


def test_an_image_without_exif_has_normal_orientation_and_no_metadata() -> None:
    facts = inspect_image(fx.png("RGB"), 10**6)["image"]
    assert isinstance(facts, dict)
    assert facts["orientation"] == "normal"
    assert facts["metadata"] == []
    assert facts["metadata_truncated"] is False


def test_transparency_and_color_space() -> None:
    rgba = inspect_image(fx.png("RGBA"), 10**6)["image"]
    assert isinstance(rgba, dict)
    assert rgba["transparency"] is True
    assert rgba["color_space"] == "rgba"
    palette = inspect_image(fx.gif_with_transparent_index(), 10**6)["image"]
    assert isinstance(palette, dict)
    assert palette["transparency"] is True
    assert palette["color_space"] == "palette"
    rgb = inspect_image(fx.png("RGB"), 10**6)["image"]
    assert isinstance(rgb, dict)
    assert rgb["transparency"] is False
    assert rgb["color_space"] == "rgb"


def test_sixteen_bit_and_cmyk_color_spaces() -> None:
    assert inspect_image(fx.tiff_16_bit(), 10**6)["image"]["color_space"] == "grayscale-16"  # type: ignore[index]
    assert inspect_image(fx.cmyk_jpeg(), 10**6)["image"]["color_space"] == "cmyk"  # type: ignore[index]


def test_metadata_is_bounded() -> None:
    facts = inspect_image(fx.jpeg_with_exif(orientation=1, gps=(1.0, 2.0), description="x" * 5000), 10**6, max_items=3)
    image = facts["image"]
    assert isinstance(image, dict)
    assert len(image["metadata"]) == 3
    assert image["metadata_truncated"] is True
    assert all(len(item["value"]) <= 1024 for item in image["metadata"])


def test_icc_and_xmp_are_named() -> None:
    names = _names(inspect_image(fx.jpeg_with_icc_and_xmp(), 10**6)["image"])  # type: ignore[arg-type]
    assert "ICCProfileDescription" in names
    assert "sRGB" in names["ICCProfileDescription"]
    assert "Station 4" in names["XMP"]


def test_control_characters_in_exif_text_are_removed() -> None:
    facts = inspect_image(fx.jpeg_with_exif(description="Pier\x00\x00 \x07view"), 10**6)["image"]
    assert _names(facts)["ImageDescription"] == "Pier view"  # type: ignore[arg-type]


def test_exif_text_with_controls_passes_the_reply_check() -> None:
    from grenslan.extraction.host import handle
    from grenslan.extraction.protocol import encode_reply
    from grenslan.extraction.replies import Inspected, parse_frame

    reply, attachments = handle({"operation": "inspect", "max_items": 100}, fx.jpeg_with_exif(description="a\x00b"))
    assert isinstance(parse_frame(encode_reply(reply, attachments), max_items=100), Inspected)
