"""Image inspection in the parser worker with Pillow: dimensions, mode, resolution and frames (PC-046).

Pillow reads the header without decoding pixels. ``max_pixels`` becomes
Pillow's decompression-bomb bound; Pillow only warns between that bound and
twice it, and the warning is made an error here, so any image claiming more
than ``max_pixels`` pixels is refused before anything is decoded.
"""

from __future__ import annotations

import io
import struct
import warnings
from typing import Any

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported
from grenslan.extraction.protocol import METADATA_VALUE_CHARS, ORIENTATION_NAMES, UNSAFE_TEXT

_FORMATS = {"PNG": "png", "JPEG": "jpeg", "WEBP": "webp", "TIFF": "tiff", "GIF": "gif"}
# Pillow opens a JPEG whose MPF header lists more pictures (a phone's gain map, a stereo pair) as MPO; it is a JPEG,
# and its frames are those pictures.
_REPORTED = {**_FORMATS, "MPO": "jpeg"}
_MAX_DPI = float(1 << 20)


def _dpi(value: object) -> tuple[float, float] | None:
    if not isinstance(value, tuple) or len(value) != 2:
        return None
    try:
        x, y = float(value[0]), float(value[1])
    except TypeError, ValueError:
        return None
    return (x, y) if 0 < x <= _MAX_DPI and 0 < y <= _MAX_DPI else None


ORIENTATIONS = dict(enumerate(ORIENTATION_NAMES, start=1))
"""EXIF orientation values by name: how a viewer turns the stored pixels into the displayed image."""
_COLOR_SPACES = {
    "1": "bilevel",
    "L": "grayscale",
    "LA": "grayscale-alpha",
    "La": "grayscale-alpha",
    "P": "palette",
    "PA": "palette-alpha",
    "RGB": "rgb",
    "RGBA": "rgba",
    "RGBa": "rgba",
    "RGBX": "rgb",
    "CMYK": "cmyk",
    "YCbCr": "ycbcr",
    "LAB": "lab",
    "HSV": "hsv",
    "I": "grayscale-32",
    "F": "grayscale-float",
}
_EXIF_IFD = 0x8769
_GPS_IFD = 0x8825
_ORIENTATION_TAG = 0x0112


def color_space(mode: str) -> str:
    """The color space a Pillow mode stores: ``rgb``, ``palette``, ``grayscale-16`` and so on."""
    if mode.startswith("I;16"):
        return "grayscale-16"
    return _COLOR_SPACES.get(mode, mode)


def _has_transparency(image: Any) -> bool:
    return "A" in image.getbands() or "a" in image.getbands() or "transparency" in image.info


def orientation_of(image: Any) -> int:
    """The image's EXIF orientation, 1 when it states none or a value outside 1 to 8."""
    try:
        value = image.getexif().get(_ORIENTATION_TAG, 1)
    except Exception:  # noqa: BLE001 - an unreadable EXIF block states no orientation
        return 1
    return value if isinstance(value, int) and value in ORIENTATIONS else 1


def _value(value: object) -> str:
    """An EXIF value as text: rationals as decimals, bytes as hex, sequences joined with commas."""
    if isinstance(value, bytes):
        text = value.hex()
    elif isinstance(value, tuple | list):
        text = ", ".join(_value(item) for item in value)
    elif isinstance(value, float) or type(value).__name__ == "IFDRational":
        try:
            number = float(value)  # type: ignore[arg-type]
        except TypeError, ValueError, ZeroDivisionError:
            return ""
        text = format(round(number, 6), "g") if number == number else ""
    else:
        text = str(value)
    return UNSAFE_TEXT.sub("", text)[:METADATA_VALUE_CHARS]


def _xmp(image: Any) -> str | None:
    packet = image.info.get("xmp") or image.info.get("XML:com.adobe.xmp")
    if isinstance(packet, bytes):
        packet = packet.decode("utf-8", "replace")
    return packet if isinstance(packet, str) and packet else None


def _icc_description(image: Any) -> str | None:
    profile = image.info.get("icc_profile")
    if not profile:
        return None
    try:
        from PIL import ImageCms

        description = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(profile)))
    except Exception:  # noqa: BLE001 - a profile that cannot be read is not described
        return None
    return description.strip() or None


def embedded_metadata(image: Any, max_items: int) -> tuple[list[dict[str, str]], bool]:
    """The image's EXIF (main, Exif and GPS directories), ICC profile description and XMP packet as named text
    values, at most ``max_items`` of them, each cut to ``METADATA_VALUE_CHARS``; and whether any were left out."""
    from PIL import ExifTags

    found: list[tuple[str, str]] = []
    try:
        exif = image.getexif()
        found.extend(
            (ExifTags.TAGS.get(tag, f"Tag{tag:#06x}"), _value(value))
            for tag, value in exif.items()
            if tag not in (_EXIF_IFD, _GPS_IFD)
        )
        found.extend(
            (ExifTags.TAGS.get(tag, f"Tag{tag:#06x}"), _value(value)) for tag, value in exif.get_ifd(_EXIF_IFD).items()
        )
        found.extend(
            (ExifTags.GPSTAGS.get(tag, f"GPSTag{tag}"), _value(value)) for tag, value in exif.get_ifd(_GPS_IFD).items()
        )
    except Exception:  # noqa: BLE001, S110 - an EXIF block that cannot be read contributes nothing
        pass
    if description := _icc_description(image):
        found.append(("ICCProfileDescription", UNSAFE_TEXT.sub("", description)[:METADATA_VALUE_CHARS]))
    if packet := _xmp(image):
        found.append(("XMP", UNSAFE_TEXT.sub("", packet)[:METADATA_VALUE_CHARS]))
    kept = [{"name": UNSAFE_TEXT.sub("", name)[:128], "value": value} for name, value in found if name]
    return kept[:max_items], len(kept) > max_items


def inspect_image(body: bytes, max_pixels: int, max_items: int = 1000) -> dict[str, object]:
    """The facts of an inspection reply for an image; raises ``LimitExceeded``, ``Malformed`` or ``Unsupported``."""
    from PIL import Image, UnidentifiedImageError  # only image requests pay for importing Pillow

    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(body), formats=list(_FORMATS))
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise LimitExceeded(f"the image has more than {max_pixels} pixels") from error
    except UnidentifiedImageError as error:
        raise Unsupported("the image format is not one this worker inspects") from error
    except (OSError, ValueError, SyntaxError) as error:
        raise Malformed("the image header could not be read") from error
    with image:
        width, height = image.size
        if width < 1 or height < 1:
            raise Malformed("the image has no pixels")
        if (reported := _REPORTED.get(str(image.format))) is None:
            raise Unsupported("the image format is not one this worker inspects")
        metadata, truncated = embedded_metadata(image, max_items)
        facts: dict[str, object] = {
            "width": width,
            "height": height,
            "mode": image.mode,
            "color_space": color_space(image.mode),
            "transparency": _has_transparency(image),
            "orientation": ORIENTATIONS[orientation_of(image)],
            "metadata": metadata,
            "metadata_truncated": truncated,
        }
        if dpi := _dpi(image.info.get("dpi")):
            facts["dpi_x"], facts["dpi_y"] = dpi
        try:
            # Counting frames reads every frame's header, so a file cut short fails here, not at open.
            frames = int(getattr(image, "n_frames", 1))
        except (OSError, ValueError, SyntaxError, TypeError, EOFError, struct.error) as error:
            raise Malformed("the image's frames could not be read") from error
        return {
            "format": reported,
            "metadata": {},
            "counts": {"frames": frames},
            "image": facts,
            "encrypted": False,
            "repaired": False,
        }


_MEDIA_TYPES = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "gif": "image/gif",
}


def check_image(data: bytes, max_pixels: int) -> dict[str, object]:
    """What ``data`` is: its media type and size when it decodes whole as an image of at most ``max_pixels``,
    otherwise a null media type. Nothing is raised: a batch reports each image on its own."""
    from PIL import Image  # only image requests pay for importing Pillow

    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=list(_FORMATS)) as image:
                width, height = image.size
                if width * height > max_pixels:
                    raise ValueError("over the pixel bound")
                image.load()
                media_type = _MEDIA_TYPES.get(_REPORTED.get(str(image.format), ""))
    except Exception:  # noqa: BLE001 - any failure to decode means the bytes are not the image claimed
        return {"media_type": None, "width": 0, "height": 0}
    if media_type is None:
        return {"media_type": None, "width": 0, "height": 0}
    return {"media_type": media_type, "width": width, "height": height}
