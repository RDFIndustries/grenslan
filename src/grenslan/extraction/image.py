"""Image inspection in the parser worker with Pillow: dimensions, mode, resolution and frames (PC-046).

Pillow reads the header without decoding pixels. ``max_pixels`` becomes
Pillow's decompression-bomb bound; Pillow only warns between that bound and
twice it, and the warning is made an error here, so any image claiming more
than ``max_pixels`` pixels is refused before anything is decoded.
"""

from __future__ import annotations

import io
import warnings

from grenslan.extraction.document import LimitExceeded, Malformed, Unsupported

_FORMATS = {"PNG": "png", "JPEG": "jpeg", "WEBP": "webp", "TIFF": "tiff", "GIF": "gif"}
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
        facts: dict[str, object] = {"width": width, "height": height, "mode": image.mode}
        if dpi := _dpi(image.info.get("dpi")):
            facts["dpi_x"], facts["dpi_y"] = dpi
        frames = int(getattr(image, "n_frames", 1))
        return {
            "format": _FORMATS[str(image.format)],
            "metadata": {},
            "counts": {"frames": frames},
            "image": facts,
            "encrypted": False,
        }
