"""Bounded, local image rendering for derived copies only."""

from __future__ import annotations

import io
from dataclasses import dataclass


class ImageRenderError(ValueError):
    """The image or requested transformation cannot be safely rendered."""


@dataclass(frozen=True)
class ImageQuality:
    width: int
    height: int
    brightness: float
    contrast: float


@dataclass(frozen=True)
class RenderedImage:
    data: bytes
    media_type: str
    quality: ImageQuality
    operations: tuple[str, ...]


_MEDIA_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "TIFF": "image/tiff", "WEBP": "image/webp"}
_MAX_PIXELS = 100_000_000


def _quality(image) -> ImageQuality:
    from PIL import ImageStat

    grayscale = image.convert("L")
    mean, deviation = ImageStat.Stat(grayscale).mean[0], ImageStat.Stat(grayscale).stddev[0]
    return ImageQuality(image.width, image.height, round(mean, 3), round(deviation, 3))


def render_image(
    data: bytes, *, rotate: int = 0, contrast: float = 1.0, deskew: float = 0.0,
    output_format: str | None = None,
) -> RenderedImage:
    """Render a bounded derived image without mutating the input bytes."""
    if not isinstance(data, bytes) or not data:
        raise ImageRenderError("Image data must be nonempty bytes")
    if rotate not in (0, 90, 180, 270):
        raise ImageRenderError("Rotation must be 0, 90, 180 or 270 degrees")
    if not 0.5 <= contrast <= 2.0:
        raise ImageRenderError("Contrast must be between 0.5 and 2.0")
    if not -15.0 <= deskew <= 15.0:
        raise ImageRenderError("Deskew angle must be between -15 and 15 degrees")

    try:
        from PIL import Image, ImageEnhance, ImageOps
        Image.MAX_IMAGE_PIXELS = _MAX_PIXELS
        with Image.open(io.BytesIO(data)) as original:
            if original.format not in _MEDIA_TYPES:
                raise ImageRenderError("Unsupported image format")
            image = ImageOps.exif_transpose(original).convert("RGB")
            if image.width * image.height > _MAX_PIXELS:
                raise ImageRenderError("Image exceeds the pixel limit")
            operations: list[str] = []
            if rotate:
                image = image.rotate(rotate, expand=True)
                operations.append(f"rotate:{rotate}")
            if deskew:
                image = image.rotate(deskew, resample=Image.Resampling.BICUBIC, expand=True)
                operations.append(f"deskew:{deskew:g}")
            if contrast != 1.0:
                image = ImageEnhance.Contrast(image).enhance(contrast)
                operations.append(f"contrast:{contrast:g}")
            fmt = (output_format or original.format).upper()
            if fmt not in _MEDIA_TYPES:
                raise ImageRenderError("Unsupported output format")
            output = io.BytesIO()
            image.save(output, format=fmt)
            quality = _quality(image)
    except ImageRenderError:
        raise
    except Exception as error:
        raise ImageRenderError("Image could not be decoded or rendered") from error
    return RenderedImage(output.getvalue(), _MEDIA_TYPES[fmt], quality, tuple(operations))
