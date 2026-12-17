"""Image transforms in the parser worker: crop, resize, thumbnail, rotate and convert (PC-046).

Geometry is on the displayed image: the chosen frame is turned by its EXIF orientation first, and a region is in
pixels of that image, or normalized to it. Only the chosen frame is decoded; an animated or multi-frame source
gives one frame, the first unless another is named. An SVG source is drawn by MuPDF first, within ``max_pixels``.

The output keeps the source's embedded metadata (EXIF, including location, ICC profile, XMP and resolution) where
the output format holds it; a format that cannot hold an item drops it and the facts say which. When the pixels
were turned, EXIF Orientation is written as 1, so a viewer does not turn them again. An output larger than
``max_pixels`` is refused before it is made, never shrunk to fit.
"""

from __future__ import annotations

import io
import math
import warnings
from collections.abc import Mapping
from typing import Any

from grenslan.extraction.detect import detect
from grenslan.extraction.document import InvalidRequest, LimitExceeded, Malformed, Unsupported
from grenslan.extraction.image import ORIENTATIONS, orientation_of

OUTPUT_FORMATS = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP", "tiff": "TIFF", "gif": "GIF"}
MEDIA_TYPES = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "gif": "image/gif",
}
_SOURCE_FORMATS = {"PNG": "png", "JPEG": "jpeg", "MPO": "jpeg", "WEBP": "webp", "TIFF": "tiff", "GIF": "gif"}
_ORIENTATION_TAG = 0x0112
_XMP_TAG = 700
_LAYOUT_TAGS = frozenset({
    254, 255, 256, 257, 258, 259, 262, 263, 266, 273, 277, 278, 279, 280, 281, 282, 283, 284, 288, 289, 290, 291,
    296, 317, 320, 322, 323, 324, 325, 338, 339, 340, 341, 513, 514, 530, 531, 532, _XMP_TAG,
})  # fmt: skip
"""TIFF tags that describe how the source file's pixels are stored, or that are carried separately: a TIFF's
EXIF holds them, and copied into the output they would describe the source's layout, not the output's."""
_ALPHA_FORMATS = frozenset({"png", "webp", "tiff"})
_EXIF_IFD = 0x8769
_PIXEL_X, _PIXEL_Y = 0xA002, 0xA003
_JPEG_MAX_EXIF = 65533
"""The most EXIF bytes a JPEG's APP1 segment holds."""
_JPEG_MAX_XMP = 65502
"""The most XMP bytes a JPEG's APP1 segment holds after its namespace header."""


def _color_model(mode: str) -> str:
    """The color model of a Pillow mode, as an ICC profile's color space names it."""
    if mode == "CMYK":
        return "cmyk"
    if mode == "LAB":
        return "lab"
    if mode in ("1", "L", "LA", "La", "I", "F") or mode.startswith("I;16"):
        return "gray"
    return "rgb"


_HOLDS = {
    "jpeg": frozenset({"exif", "icc", "xmp", "dpi"}),
    "png": frozenset({"exif", "icc", "xmp", "dpi"}),
    "webp": frozenset({"exif", "icc", "xmp"}),
    "tiff": frozenset({"exif", "icc", "xmp", "dpi"}),
    "gif": frozenset(),
}
"""The embedded metadata each output format holds."""
_UPRIGHT: dict[int, Any] = {}


def _transposes() -> dict[int, Any]:
    from PIL import Image

    if not _UPRIGHT:
        _UPRIGHT.update(
            {
                2: Image.Transpose.FLIP_LEFT_RIGHT,
                3: Image.Transpose.ROTATE_180,
                4: Image.Transpose.FLIP_TOP_BOTTOM,
                5: Image.Transpose.TRANSPOSE,
                6: Image.Transpose.ROTATE_270,
                7: Image.Transpose.TRANSVERSE,
                8: Image.Transpose.ROTATE_90,
            }
        )
    return _UPRIGHT


def _number(spec: Mapping[str, object], name: str, *, required: bool = False) -> float | None:
    value = spec.get(name)
    if value is None:
        if required:
            raise InvalidRequest(f"this operation needs {name}")
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise InvalidRequest(f"{name} is a number")
    return float(value)


def _positive(spec: Mapping[str, object], name: str) -> int:
    value = _number(spec, name, required=True)
    if value is None or value < 1 or value != int(value):
        raise InvalidRequest(f"{name} is a positive whole number")
    return int(value)


class _Source:
    """The chosen frame, decoded, and the metadata it carries."""

    def __init__(self, image: Any, *, format: str, frame: int, frames: int, svg: Any = None) -> None:
        self.image = image
        self.format = format
        self.frame = frame
        self.frames = frames
        self.svg = svg
        self.exif: Any = None
        self.icc: bytes | None = None
        self.xmp: bytes | None = None
        self.dpi: tuple[float, float] | None = None
        self.orientation = 1
        self.mode = image.mode
        """The decoded frame's mode, before any conversion."""


def frames_message(count: int) -> str:
    """How many frames an image has, in words."""
    return "the image has 1 frame" if count == 1 else f"the image has {count} frames"


def _open_raster(body: bytes, frame: int | None, max_pixels: int) -> _Source:
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(body), formats=["PNG", "JPEG", "WEBP", "TIFF", "GIF"])
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise LimitExceeded(f"the image has more than {max_pixels} pixels") from error
    except (OSError, ValueError, SyntaxError) as error:
        raise Malformed("the image could not be read") from error
    format = _SOURCE_FORMATS.get(str(image.format))
    if format is None:
        raise Unsupported("the image format is not one this worker transforms")
    frames = int(getattr(image, "n_frames", 1))
    chosen = frame or 1
    if not 1 <= chosen <= frames:
        raise InvalidRequest(f"{frames_message(frames)}; frame {chosen} is not one of them")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image.seek(chosen - 1)
            if image.width * image.height > max_pixels:
                raise LimitExceeded(f"frame {chosen} of the image has more than {max_pixels} pixels")
            decoded = image.copy()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise LimitExceeded(f"frame {chosen} of the image has more than {max_pixels} pixels") from error
    except (OSError, ValueError, SyntaxError, EOFError) as error:
        raise Malformed("the image's pixels could not be read") from error
    source = _Source(decoded, format=format, frame=chosen, frames=frames)
    source.orientation = orientation_of(image)
    try:
        exif = image.getexif()
        for tag in _LAYOUT_TAGS:
            exif.pop(tag, None)
        source.exif = exif if len(exif) or exif.get_ifd(0x8825) or exif.get_ifd(0x8769) else None
    except Exception:  # noqa: BLE001 - an EXIF block that cannot be read is not carried
        source.exif = None
    icc = image.info.get("icc_profile")
    source.icc = icc if isinstance(icc, bytes) and icc else None
    xmp = image.info.get("xmp") or image.info.get("XML:com.adobe.xmp")
    source.xmp = xmp.encode("utf-8") if isinstance(xmp, str) else xmp if isinstance(xmp, bytes) and xmp else None
    dpi = image.info.get("dpi")
    if isinstance(dpi, tuple) and len(dpi) == 2:
        try:
            source.dpi = (float(dpi[0]), float(dpi[1]))
        except TypeError, ValueError:
            source.dpi = None
    image.close()
    return source


def _open_svg(body: bytes, frame: int | None, max_pixels: int, max_items: int, max_depth: int) -> _Source:
    from grenslan.extraction.svg import open_svg, rasterize_svg

    if frame not in (None, 1):
        raise InvalidRequest(f"{frames_message(1)}; frame {frame} is not one of them")
    document, facts = open_svg(body, max_items=max_items, max_depth=max_depth)
    with document:
        image = rasterize_svg(document, max_pixels=max_pixels)
    return _Source(image, format="svg", frame=1, frames=1, svg=facts)


def upright(image: Any, orientation: int) -> Any:
    """``image`` turned as its EXIF ``orientation`` says, so its pixels are as they are displayed."""
    return image.transpose(_transposes()[orientation]) if orientation != 1 else image


def grayscale(image: Any) -> Any:
    """``image`` as 8-bit grayscale, with any transparency composited on white."""
    from PIL import Image

    if image.mode in ("I", "F") or image.mode.startswith("I;16"):
        return _to_eight_bit(image)
    if _has_alpha(image):
        rgba = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba)
    return image.convert("L")


def crop_box(region: object, size: tuple[int, int]) -> tuple[int, int, int, int]:
    """The box (left, top, right, bottom) a region names, in pixels of an image of ``size``, clipped to it.

    ``region`` is ``[space, x, y, width, height]`` with space ``pixels`` or ``normalized``; raises
    ``InvalidRequest`` for any other region or one wholly outside the image."""
    if not isinstance(region, list | tuple) or len(region) != 5:
        raise InvalidRequest("a region is a space and four numbers")
    space, *values = region
    if space not in ("pixels", "normalized"):
        raise InvalidRequest("a region of an image is in pixels or normalized, not points")
    if not all(isinstance(value, int | float) and not isinstance(value, bool) for value in values):
        raise InvalidRequest("a region is four numbers")
    x, y, width, height = (float(value) for value in values)
    if min(x, y) < 0 or width <= 0 or height <= 0 or not all(math.isfinite(v) for v in (x, y, width, height)):
        raise InvalidRequest("a region has a nonnegative origin and a positive width and height")
    image_width, image_height = size
    if space == "normalized":
        if x + width > 1 or y + height > 1:
            raise InvalidRequest("a normalized region lies within 0 and 1")
        x, width = x * image_width, width * image_width
        y, height = y * image_height, height * image_height
    left, top = round(x), round(y)
    right, bottom = min(image_width, round(x + width)), min(image_height, round(y + height))
    if left >= right or top >= bottom:
        raise InvalidRequest(f"the region lies outside the image, which is {image_width} by {image_height} pixels")
    return left, top, right, bottom


def _bounded(size: tuple[int, int], max_pixels: int) -> tuple[int, int]:
    width, height = size
    if width * height > max_pixels:
        raise LimitExceeded(f"the transformed image would have more than {max_pixels} pixels")
    return size


def _has_alpha(image: Any) -> bool:
    return image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info


def _to_eight_bit(image: Any) -> Any:
    """A 16-bit grayscale image as 8-bit grayscale by its bit depth; a 32-bit or floating-point one scaled to its
    range, which has no fixed depth."""
    if image.mode.startswith("I;16"):
        return image.convert("I").point(lambda value: value / 256).convert("L")
    if image.mode in ("I", "F"):
        low, high = image.getextrema()
        span = (high - low) or 1
        return image.point(lambda value: (value - low) * 255 / span).convert("L")
    return image


def _for_format(image: Any, format: str) -> tuple[Any, bool]:
    """``image`` in a mode ``format`` writes, and whether its transparency was composited on white."""
    from PIL import Image

    if image.mode in ("I", "F") or image.mode.startswith("I;16"):
        if format in ("png", "tiff"):
            return image, False
        image = _to_eight_bit(image)
    if format == "jpeg":
        if _has_alpha(image):
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            return Image.alpha_composite(background, rgba).convert("RGB"), True
        if image.mode not in ("L", "RGB", "CMYK"):
            return image.convert("RGB"), False
        return image, False
    if format == "webp":
        if image.mode not in ("RGB", "RGBA"):
            return image.convert("RGBA" if _has_alpha(image) else "RGB"), False
        return image, False
    if format == "png" and image.mode in ("CMYK", "YCbCr", "LAB", "HSV"):
        return image.convert("RGB"), False
    if format == "gif" and image.mode not in ("P", "L", "1"):
        return image.convert("RGBA" if _has_alpha(image) else "RGB"), False
    return image, False


def _rotated(image: Any, degrees: float, format: str, max_pixels: int) -> Any:
    from PIL import Image

    turn = degrees % 360
    if turn % 90 == 0:
        steps = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_270}
        return image.transpose(steps[int(turn)]) if turn else image
    if image.mode in ("I", "F") or image.mode.startswith("I;16"):
        # A conversion to RGB clips values above 255: bring them to 8 bits first.
        image = _to_eight_bit(image)
    radians = math.radians(turn)
    width, height = image.size
    expanded = (
        math.ceil(abs(width * math.cos(radians)) + abs(height * math.sin(radians))),
        math.ceil(abs(width * math.sin(radians)) + abs(height * math.cos(radians))),
    )
    _bounded(expanded, max_pixels)
    if format in _ALPHA_FORMATS:
        return image.convert("RGBA").rotate(turn, resample=Image.Resampling.BICUBIC, expand=True)
    base = image.convert("RGB")
    return base.rotate(turn, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(255, 255, 255))


def _apply(source: _Source, spec: Mapping[str, object], format: str, max_pixels: int) -> tuple[Any, dict[str, Any]]:
    from PIL import Image

    image = source.image
    facts: dict[str, Any] = {}
    operation = spec.get("operation")
    lanczos = Image.Resampling.LANCZOS
    if operation == "crop":
        if spec.get("region") is None:
            raise InvalidRequest("a crop names its region")
        left, top, right, bottom = crop_box(spec.get("region"), image.size)
        image = image.crop((left, top, right, bottom))
        facts["region"] = [left, top, right - left, bottom - top]
    elif operation == "resize":
        width, height = _positive(spec, "width"), _positive(spec, "height")
        if spec.get("preserve_aspect_ratio", True):
            scale = min(width / image.width, height / image.height)
            width, height = max(1, round(image.width * scale)), max(1, round(image.height * scale))
        image = image.resize(_bounded((width, height), max_pixels), lanczos)
    elif operation == "thumbnail":
        max_width, max_height = _positive(spec, "max_width"), _positive(spec, "max_height")
        scale = min(1.0, max_width / image.width, max_height / image.height)
        if scale < 1:
            size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
            image = image.resize(size, lanczos)
    elif operation == "rotate":
        degrees = _number(spec, "degrees", required=True) or 0.0
        image = _rotated(image, degrees, format, max_pixels)
        turn = degrees % 360
        facts["degrees"] = int(turn) if turn == int(turn) else turn
    elif operation != "convert":
        raise InvalidRequest("the operation is crop, resize, thumbnail, rotate or convert")
    _bounded(image.size, max_pixels)
    return image, facts


def _saved(image: Any, source: _Source, format: str, turned: bool) -> tuple[bytes, list[str], list[str]]:
    """The encoded image, and which embedded metadata it kept and which its format dropped."""
    from PIL import PngImagePlugin, TiffImagePlugin

    present = {
        "exif": source.exif is not None,
        "icc": source.icc is not None,
        "xmp": source.xmp is not None,
        "dpi": source.dpi is not None,
    }
    holds = set(_HOLDS[format])
    if _color_model(source.mode) != _color_model(image.mode):
        # A profile describes the source's color model; on pixels of another it would misrender them.
        holds.discard("icc")
    if format == "jpeg" and source.xmp is not None and len(source.xmp) > _JPEG_MAX_XMP:
        holds.discard("xmp")
    exif_bytes = b""
    if source.exif is not None and "exif" in holds:
        exif = source.exif
        if turned and _ORIENTATION_TAG in exif:
            exif[_ORIENTATION_TAG] = 1
        dimensions = exif.get_ifd(_EXIF_IFD)
        for tag, value in ((_PIXEL_X, image.width), (_PIXEL_Y, image.height)):
            if tag in dimensions:
                dimensions[tag] = value
        if format == "tiff" and "xmp" in holds and source.xmp is not None:
            # A TIFF writer given both EXIF and its own tags drops the EXIF's GPS directory: XMP rides in the EXIF.
            exif[_XMP_TAG] = source.xmp
        exif_bytes = exif.tobytes()
        if format == "jpeg" and len(exif_bytes) > _JPEG_MAX_EXIF:
            holds.discard("exif")
    kept = [name for name, there in present.items() if there and name in holds]
    dropped = [name for name, there in present.items() if there and name not in holds]
    params: dict[str, Any] = {}
    if "exif" in kept:
        params["exif"] = exif_bytes
    if "icc" in kept:
        params["icc_profile"] = source.icc
    if "dpi" in kept:
        params["dpi"] = source.dpi
    if "xmp" in kept:
        if format == "png":
            info = PngImagePlugin.PngInfo()
            info.add_itxt("XML:com.adobe.xmp", (source.xmp or b"").decode("utf-8", "replace"))
            params["pnginfo"] = info
        elif format == "tiff" and "exif" in kept:
            pass
        elif format == "tiff":
            directory = TiffImagePlugin.ImageFileDirectory_v2()
            directory[_XMP_TAG] = source.xmp
            params["tiffinfo"] = directory
        else:
            params["xmp"] = source.xmp
    if format in ("jpeg", "webp"):
        params["quality"] = 90
    out = io.BytesIO()
    image.save(out, format=OUTPUT_FORMATS[format], **params)
    return out.getvalue(), kept, dropped


def transform_image(
    body: bytes, spec: Mapping[str, object], *, max_pixels: int, max_items: int, max_depth: int
) -> tuple[dict[str, object], bytes]:
    """The transformed image and its facts; raises ``InvalidRequest``, ``LimitExceeded``, ``Malformed`` or
    ``Unsupported``."""
    frame = spec.get("frame")
    if frame is not None and (isinstance(frame, bool) or not isinstance(frame, int) or frame < 1):
        raise InvalidRequest("frame is a one-based frame number")
    if detect(body, "").binary == "svg":
        source = _open_svg(body, frame, max_pixels, max_items, max_depth)
    else:
        source = _open_raster(body, frame, max_pixels)
    requested = spec.get("format")
    if requested is not None and requested not in OUTPUT_FORMATS:
        raise InvalidRequest("the output format is png, jpeg, webp, tiff or gif")
    format = str(requested or (source.format if source.format in OUTPUT_FORMATS else "png"))
    turned = source.orientation != 1
    if turned:
        source.image = upright(source.image, source.orientation)
    image, facts = _apply(source, spec, format, max_pixels)
    image, composited = _for_format(image, format)
    data, kept, dropped = _saved(image, source, format, turned)
    facts.update(
        {
            "operation": str(spec.get("operation")),
            "format": format,
            "media_type": MEDIA_TYPES[format],
            "width": image.width,
            "height": image.height,
            "frame": source.frame,
            "frames": source.frames,
            "source_format": source.format,
            "orientation_applied": ORIENTATIONS[source.orientation],
            "metadata_kept": kept,
            "metadata_dropped": dropped,
        }
    )
    if composited:
        facts["composited_on"] = "white"
    if source.svg is not None:
        facts["styled"] = source.svg.styled
        facts["external_references"] = source.svg.external_references
    return facts, data
