"""Repeat local OCR over explicitly bounded image regions."""

from __future__ import annotations

import io
from dataclasses import dataclass

from .ocr import recognize_tesseract


@dataclass(frozen=True)
class OcrRegion:
    region_id: str
    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class OcrCandidate:
    region_id: str
    language: str
    text: str


@dataclass(frozen=True)
class RegionOcrResult:
    status: str
    candidates: tuple[OcrCandidate, ...] = ()
    issues: tuple[tuple[str, str, str | None], ...] = ()


def repeat_ocr_regions(
    image_bytes: bytes, regions: tuple[OcrRegion, ...], *,
    languages: tuple[str, ...] = ("eng",), timeout: float = 30.0,
) -> RegionOcrResult:
    """Run bounded OCR attempts over crops and retain every unconfirmed candidate."""
    if not isinstance(image_bytes, bytes) or not image_bytes:
        return RegionOcrResult("UNREADABLE", issues=(("INPUT_INVALID", "Image input must be nonempty bytes", None),))
    if not regions or len(regions) > 32:
        return RegionOcrResult("REVIEW", issues=(("REGION_LIMIT", "One to 32 regions are required", None),))
    if not languages or len(languages) > 8:
        return RegionOcrResult("REVIEW", issues=(("LANGUAGE_LIMIT", "One to eight OCR languages are required", None),))
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as source:
            source.load()
            candidates: list[OcrCandidate] = []
            issues: list[tuple[str, str, str | None]] = []
            for region in regions:
                if not region.region_id or min(region.left, region.top, region.width, region.height) < 0:
                    issues.append(("REGION_INVALID", "Region coordinates must be nonnegative", region.region_id or None))
                    continue
                right, bottom = region.left + region.width, region.top + region.height
                if region.width == 0 or region.height == 0 or right > source.width or bottom > source.height:
                    issues.append(("REGION_OUT_OF_BOUNDS", "Region exceeds image bounds", region.region_id))
                    continue
                crop = source.crop((region.left, region.top, right, bottom)).convert("RGB")
                output = io.BytesIO()
                crop.save(output, format="PNG")
                for language in languages:
                    try:
                        text = recognize_tesseract(output.getvalue(), language=language, timeout=timeout).strip()
                    except (RuntimeError, TimeoutError, ValueError) as error:
                        issues.append(("OCR_FAILED", str(error), region.region_id))
                        continue
                    if text:
                        candidates.append(OcrCandidate(region.region_id, language, text))
            if not candidates and issues:
                return RegionOcrResult("REVIEW", issues=tuple(issues))
            return RegionOcrResult("REVIEW", tuple(candidates), tuple(issues))
    except Exception:
        return RegionOcrResult("UNREADABLE", issues=(("IMAGE_DECODE_FAILED", "Image could not be decoded", None),))
