"""Image transforms in the parser worker: geometry on the displayed image, frames, formats and kept metadata."""

from __future__ import annotations

import io
from typing import Any

import image_fixtures as fx
import pytest
from PIL import Image

from grenslan.extraction.document import InvalidRequest, LimitExceeded
from grenslan.extraction.host import handle
from grenslan.extraction.image import ORIENTATIONS
from grenslan.extraction.image_transform import transform_image
from grenslan.extraction.protocol import encode_reply
from grenslan.extraction.replies import HostFailure, Transformed, parse_frame

BOUNDS: dict[str, int] = {"max_pixels": 10_000_000, "max_items": 100, "max_depth": 64}
SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><style>rect{fill:red}</style>'
    b'<rect width="40" height="20"/></svg>'
)


def run(body: bytes, **spec: Any) -> tuple[dict[str, Any], bytes]:
    return transform_image(body, spec, **BOUNDS)


def opened(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def pixel(image: Image.Image, at: tuple[int, int]) -> tuple[int, ...]:
    value = image.convert("RGBA").getpixel(at)
    assert isinstance(value, tuple)
    return value


def is_red(pixel: Any) -> bool:
    red, green, blue = pixel[:3]
    return bool(red > 200 and green < 70 and blue < 70)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_crop_reads_the_displayed_image(orientation: int) -> None:
    facts, data = run(fx.marked_jpeg(orientation), operation="crop", region=["pixels", 0, 0, 10, 10])
    image = opened(data)
    assert image.size == (10, 10)
    assert is_red(image.convert("RGB").getpixel((5, 5)))
    assert facts["orientation_applied"] == ORIENTATIONS[orientation]
    assert image.getexif().get(fx.ORIENTATION, 1) == 1


def test_normalized_crop_of_the_displayed_image() -> None:
    _, data = run(fx.marked_jpeg(6), operation="crop", region=["normalized", 0.5, 0.5, 0.5, 0.5])
    assert opened(data).size == (30, 20)


def test_gps_is_kept_through_resize() -> None:
    facts, data = run(fx.jpeg_with_exif(gps=(45.5, -122.6)), operation="resize", width=20, height=20)
    gps = opened(data).getexif().get_ifd(fx.GPS_IFD)
    assert gps[1] == "N"
    assert gps[3] == "W"
    assert float(gps[2][0]) == 45
    assert "exif" in facts["metadata_kept"]


def test_icc_and_xmp_are_kept() -> None:
    facts, data = run(fx.jpeg_with_icc_and_xmp(), operation="convert", format="png")
    image = opened(data)
    assert image.info.get("icc_profile") == fx.srgb_profile()
    assert {"icc", "xmp"} <= set(facts["metadata_kept"])


def test_gif_output_drops_exif_and_says_so() -> None:
    facts, data = run(fx.jpeg_with_exif(gps=(1.0, 1.0)), operation="convert", format="gif")
    assert "exif" in facts["metadata_dropped"]
    assert opened(data).format == "GIF"


@pytest.mark.parametrize("format", ["GIF", "WEBP", "TIFF"])
def test_frames_default_to_the_first_and_can_be_chosen(format: str) -> None:
    body = fx.animated(format)
    facts, data = run(body, operation="convert", format="png")
    assert (facts["frame"], facts["frames"]) == (1, 3)
    assert is_red(opened(data).convert("RGB").getpixel((5, 5)))
    facts, data = run(body, operation="convert", format="png", frame=3)
    assert facts["frame"] == 3
    assert pixel(opened(data), (5, 5))[2] > 200


def test_a_frame_beyond_the_count_is_invalid() -> None:
    with pytest.raises(InvalidRequest, match="3 frames"):
        run(fx.animated("GIF"), operation="convert", format="png", frame=4)


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_transparency_to_jpeg_is_composited_on_white(mode: str) -> None:
    body = fx.gif_with_transparent_index() if mode == "P" else fx.png(mode)
    facts, data = run(body, operation="convert", format="jpeg")
    assert facts["composited_on"] == "white"
    assert opened(data).mode in ("RGB", "L")


def test_cmyk_and_sixteen_bit_convert() -> None:
    assert opened(run(fx.cmyk_jpeg(), operation="convert", format="png")[1]).format == "PNG"
    assert opened(run(fx.tiff_16_bit(), operation="convert", format="webp")[1]).format == "WEBP"
    assert opened(run(fx.tiff_16_bit(), operation="convert", format="jpeg")[1]).format == "JPEG"


def test_rotate_by_quarter_turns_is_exact() -> None:
    facts, data = run(fx.png("RGB", (16, 12)), operation="rotate", degrees=90)
    assert opened(data).size == (12, 16)
    assert facts["degrees"] == 90


def test_rotate_arbitrary_angle_expands_with_transparent_corners() -> None:
    _, data = run(fx.png("RGB", (100, 50)), operation="rotate", degrees=45)
    image = opened(data)
    assert image.width > 100
    assert image.mode == "RGBA"
    assert pixel(image, (0, 0))[3] == 0


def test_thumbnail_never_enlarges() -> None:
    facts, data = run(fx.png("RGB", (50, 50)), operation="thumbnail", max_width=800, max_height=800)
    assert opened(data).size == (50, 50)
    assert (facts["width"], facts["height"]) == (50, 50)


def test_resize_keeps_the_aspect_ratio_unless_told_not_to() -> None:
    assert opened(run(fx.png("RGB", (40, 20)), operation="resize", width=20, height=20)[1]).size == (20, 10)
    exact = run(fx.png("RGB", (40, 20)), operation="resize", width=20, height=20, preserve_aspect_ratio=False)
    assert opened(exact[1]).size == (20, 20)


def test_resize_over_max_pixels_is_refused() -> None:
    with pytest.raises(LimitExceeded):
        transform_image(
            fx.png("RGB"),
            {"operation": "resize", "width": 5000, "height": 5000, "preserve_aspect_ratio": False},
            max_pixels=1_000_000,
            max_items=100,
            max_depth=64,
        )


def test_crop_partly_outside_is_clipped_and_wholly_outside_refused() -> None:
    facts, data = run(fx.png("RGB", (16, 12)), operation="crop", region=["pixels", 10, 6, 20, 20])
    assert opened(data).size == (6, 6)
    assert facts["region"] == [10, 6, 6, 6]
    with pytest.raises(InvalidRequest, match="outside"):
        run(fx.png("RGB", (16, 12)), operation="crop", region=["pixels", 20, 0, 5, 5])


def test_points_region_is_invalid() -> None:
    with pytest.raises(InvalidRequest, match="pixels or normalized"):
        run(fx.png("RGB"), operation="crop", region=["points", 0, 0, 5, 5])


def test_output_keeps_the_source_format_when_none_is_named() -> None:
    facts, data = run(fx.png("RGB", (40, 20)), operation="thumbnail", max_width=10, max_height=10)
    assert facts["format"] == "png"
    assert opened(data).format == "PNG"


def test_svg_source_converts_to_png_and_notes_its_styles() -> None:
    facts, data = run(SVG, operation="thumbnail", max_width=20, max_height=20)
    assert (facts["format"], facts["source_format"]) == ("png", "svg")
    assert facts["styled"] is True
    assert opened(data).size == (20, 10)


def _reply(header: dict[str, object], body: bytes) -> object:
    reply, attachments = handle({"max_items": 100, "max_recursion": 64, "max_pixels": 10**7, **header}, body)
    return parse_frame(encode_reply(reply, attachments), max_items=100)


def test_host_transform_reply_validates() -> None:
    spec = {"operation": "crop", "region": ["pixels", 0, 0, 4, 4], "format": "webp"}
    found = _reply({"operation": "transform", "transform": spec}, fx.png("RGB"))
    assert isinstance(found, Transformed)
    assert found.facts["format"] == "webp"
    assert found.attachments[0].media_type == "image/webp"


def test_host_maps_an_invalid_request() -> None:
    found = _reply({"operation": "transform", "transform": {"operation": "convert", "frame": 9}}, fx.png("RGB"))
    assert isinstance(found, HostFailure)
    assert found.code == "invalid"


def test_tiff_output_keeps_exif_icc_and_xmp_together() -> None:
    body = fx.encode(
        Image.new("RGB", (8, 8)),
        "JPEG",
        exif=fx.exif_for(gps=(10.0, 20.0)).tobytes(),
        icc_profile=fx.srgb_profile(),
        xmp=fx.XMP_PACKET,
    )
    facts, data = run(body, operation="convert", format="tiff")
    image = opened(data)
    assert {"exif", "icc", "xmp"} <= set(facts["metadata_kept"])
    assert image.getexif().get_ifd(fx.GPS_IFD)[1] == "N"
    assert image.info.get("icc_profile") == fx.srgb_profile()
    assert b"Station 4" in bytes(image.tag_v2[700])  # type: ignore[attr-defined]


@pytest.mark.parametrize("output", ["tiff", "png", "jpeg"])
def test_a_tiffs_own_layout_tags_are_not_carried(output: str) -> None:
    body = fx.encode(Image.new("RGB", (40, 20), "white"), "TIFF")
    facts, data = run(body, operation="crop", region=["pixels", 0, 0, 10, 10], format=output)
    image = opened(data)
    assert image.size == (10, 10)
    assert 256 not in image.getexif() or output == "tiff"
    assert image.getexif().get(256, 10) == 10
    assert "exif" not in facts["metadata_kept"]


def _png_with(xmp: str | None = None, description: str | None = None) -> bytes:
    from PIL import PngImagePlugin

    params: dict[str, Any] = {}
    if xmp is not None:
        info = PngImagePlugin.PngInfo()
        info.add_itxt("XML:com.adobe.xmp", xmp)
        params["pnginfo"] = info
    if description is not None:
        exif = Image.Exif()
        exif[0x010E] = description
        params["exif"] = exif.tobytes()
    return fx.encode(Image.new("RGB", (8, 8), "white"), "PNG", **params)


def test_jpeg_drops_xmp_too_large_for_it() -> None:
    facts, data = run(_png_with(xmp="<x>" + "a" * 100_000 + "</x>"), operation="convert", format="jpeg")
    assert "xmp" in facts["metadata_dropped"]
    assert opened(data).size == (8, 8)


def test_jpeg_drops_exif_too_large_for_it() -> None:
    facts, data = run(_png_with(description="b" * 70_000), operation="convert", format="jpeg")
    assert "exif" in facts["metadata_dropped"]
    assert opened(data).size == (8, 8)


def _sixteen_bit(value: int, size: tuple[int, int] = (64, 64)) -> bytes:
    return fx.encode(Image.new("I;16", size, value), "PNG")


def test_a_sixteen_bit_image_keeps_its_brightness_when_turned_at_an_angle() -> None:
    _, data = run(_sixteen_bit(30000), operation="rotate", degrees=30, format="png")
    image = opened(data)
    level = pixel(image, (image.width // 2, image.height // 2))
    assert 100 <= level[0] <= 135


def test_a_uniform_sixteen_bit_image_keeps_its_brightness_in_eight_bits() -> None:
    _, data = run(_sixteen_bit(30000), operation="convert", format="webp")
    level = pixel(opened(data), (4, 4))
    assert 100 <= level[0] <= 135


def test_an_icc_profile_is_dropped_when_the_color_model_changes() -> None:
    from PIL import ImageCms

    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    body = fx.encode(Image.new("CMYK", (8, 8)), "JPEG", icc_profile=profile)
    facts, _ = run(body, operation="convert", format="png")
    assert "icc" in facts["metadata_dropped"]
    kept, _ = run(fx.encode(Image.new("RGB", (8, 8)), "JPEG", icc_profile=profile), operation="convert", format="png")
    assert "icc" in kept["metadata_kept"]


def test_exif_pixel_dimensions_follow_the_output() -> None:
    exif = Image.Exif()
    exif.get_ifd(0x8769).update({0xA002: 40, 0xA003: 20})
    body = fx.encode(Image.new("RGB", (40, 20)), "JPEG", exif=exif.tobytes())
    _, data = run(body, operation="crop", region=["pixels", 0, 0, 10, 5])
    dimensions = opened(data).getexif().get_ifd(0x8769)
    assert (dimensions[0xA002], dimensions[0xA003]) == (10, 5)


def test_a_large_angle_is_recorded_as_its_turn() -> None:
    found = _reply(
        {"operation": "transform", "transform": {"operation": "rotate", "degrees": 10_000_090}}, fx.png("RGB")
    )
    assert isinstance(found, Transformed), found
    assert found.facts["degrees"] == 10


def _frames(*sizes: tuple[int, int]) -> bytes:
    first, *rest = (Image.new("L", size, 255) for size in sizes)
    return fx.encode(first, "TIFF", save_all=True, append_images=rest)


@pytest.mark.parametrize("size", [(1500, 1000), (2000, 2000)])
def test_a_later_frame_over_the_pixel_bound_is_refused(size: tuple[int, int]) -> None:
    body = _frames((10, 10), size)
    with pytest.raises(LimitExceeded):
        transform_image(body, {"operation": "convert", "frame": 2}, max_pixels=1_000_000, max_items=100, max_depth=64)


def test_a_one_frame_image_says_so() -> None:
    with pytest.raises(InvalidRequest, match="has 1 frame;"):
        run(fx.png("RGB"), operation="convert", frame=2)
