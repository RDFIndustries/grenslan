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

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported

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


def inspect_image(body: bytes, max_pixels: int) -> dict[str, object]:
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
        facts: dict[str, object] = {"width": width, "height": height, "mode": image.mode}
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
