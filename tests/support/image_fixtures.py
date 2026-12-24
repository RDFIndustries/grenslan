"""Images generated for the image tests: embedded metadata, orientations, transparency, frames and color modes."""

from __future__ import annotations

import io
from collections.abc import Sequence
from fractions import Fraction

from PIL import Image, ImageCms

ORIENTATION = 0x0112
GPS_IFD = 0x8825
EXIF_IFD = 0x8769
RED = (255, 0, 0)
BLUE = (0, 0, 255)
WHITE = (255, 255, 255)

XMP_PACKET = (
    b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Station 4</dc:title>'
    b"</rdf:Description></rdf:RDF></x:xmpmeta>"
    b'<?xpacket end="w"?>'
)


def _dms(value: float) -> tuple[Fraction, Fraction, Fraction]:
    value = abs(value)
    degrees = int(value)
    minutes_float = (value - degrees) * 60
    minutes = int(minutes_float)
    seconds = Fraction(round((minutes_float - minutes) * 60 * 10000), 10000)
    return Fraction(degrees), Fraction(minutes), seconds


def exif_for(
    *, orientation: int | None = None, gps: tuple[float, float] | None = None, description: str | None = None
) -> Image.Exif:
    exif = Image.Exif()
    if orientation is not None:
        exif[ORIENTATION] = orientation
    if description is not None:
        exif[0x010E] = description
    if gps is not None:
        latitude, longitude = gps
        ifd = exif.get_ifd(GPS_IFD)
        ifd[1] = "N" if latitude >= 0 else "S"
        ifd[2] = _dms(latitude)
        ifd[3] = "E" if longitude >= 0 else "W"
        ifd[4] = _dms(longitude)
    return exif


def encode(image: Image.Image, format: str, **params: object) -> bytes:
    out = io.BytesIO()
    image.save(out, format=format, **params)
    return out.getvalue()


def png(mode: str = "RGB", size: tuple[int, int] = (16, 12)) -> bytes:
    color: object = {"RGBA": (10, 20, 30, 128), "LA": (40, 128), "L": 90, "1": 1}.get(mode, (10, 20, 30))
    return encode(Image.new(mode, size, color), "PNG")  # type: ignore[arg-type]


def jpeg_with_exif(
    *,
    orientation: int | None = None,
    gps: tuple[float, float] | None = None,
    description: str | None = None,
    size: tuple[int, int] = (40, 30),
) -> bytes:
    exif = exif_for(orientation=orientation, gps=gps, description=description)
    return encode(Image.new("RGB", size, (120, 130, 140)), "JPEG", exif=exif.tobytes())


def gif_with_transparent_index() -> bytes:
    image = Image.new("P", (8, 8), 0)
    image.putpalette([0, 0, 0, 255, 255, 255] + [0] * 762)
    return encode(image, "GIF", transparency=0)


def srgb_profile() -> bytes:
    return bytes(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())


def jpeg_with_icc_and_xmp() -> bytes:
    return encode(Image.new("RGB", (20, 20), WHITE), "JPEG", icc_profile=srgb_profile(), xmp=XMP_PACKET)


def marked_upright(size: tuple[int, int] = (60, 40)) -> Image.Image:
    """An upright image, blue, with a red marker in its top-left corner."""
    image = Image.new("RGB", size, BLUE)
    image.paste(RED, (0, 0, 12, 12))
    return image


# Stored pixels that a viewer turns back into ``marked_upright`` under each EXIF orientation.
_STORED = {
    1: (),
    2: (Image.Transpose.FLIP_LEFT_RIGHT,),
    3: (Image.Transpose.ROTATE_180,),
    4: (Image.Transpose.FLIP_TOP_BOTTOM,),
    5: (Image.Transpose.TRANSPOSE,),
    6: (Image.Transpose.ROTATE_90,),
    7: (Image.Transpose.TRANSVERSE,),
    8: (Image.Transpose.ROTATE_270,),
}


def marked_jpeg(orientation: int, *, gps: tuple[float, float] | None = None) -> bytes:
    """A JPEG whose displayed image (after its EXIF orientation) is ``marked_upright``."""
    stored = marked_upright()
    for step in _STORED[orientation]:
        stored = stored.transpose(step)
    exif = exif_for(orientation=orientation, gps=gps)
    return encode(stored, "JPEG", exif=exif.tobytes(), quality=95)


def animated(format: str, colors: Sequence[tuple[int, int, int]] = (RED, (0, 255, 0), BLUE)) -> bytes:
    frames = [Image.new("RGB", (10, 10), color) for color in colors]
    params: dict[str, object] = {"save_all": True, "append_images": frames[1:]}
    if format in ("GIF", "WEBP"):
        params["duration"] = 100
        params["loop"] = 0
    if format == "WEBP":
        params["lossless"] = True
    return encode(frames[0], format, **params)


def cmyk_jpeg() -> bytes:
    return encode(Image.new("CMYK", (12, 12), (0, 255, 255, 0)), "JPEG")


def tiff_16_bit() -> bytes:
    return encode(Image.new("I;16", (12, 12), 40000), "TIFF")
