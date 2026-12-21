"""Offline OCR adapter discovery and bounded Tesseract execution."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class OcrAvailability:
    engine: str
    status: str
    version: str | None = None
    detail: str | None = None


def tesseract_availability() -> OcrAvailability:
    executable = shutil.which("tesseract")
    if executable is None:
        return OcrAvailability("tesseract", "UNAVAILABLE", detail="executable not found")
    try:
        result = subprocess.run(
            [executable, "--version"], capture_output=True, text=True,
            check=False, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return OcrAvailability("tesseract", "UNAVAILABLE", detail="version check failed")
    if result.returncode != 0:
        return OcrAvailability("tesseract", "UNAVAILABLE", detail="version check failed")
    first_line = (result.stdout or result.stderr).splitlines()
    return OcrAvailability("tesseract", "AVAILABLE", first_line[0] if first_line else None)


def recognize_tesseract(image_bytes: bytes, *, language: str = "eng", timeout: float = 30.0) -> str:
    """Recognize an image from stdin without creating files or network requests."""
    if not isinstance(image_bytes, bytes) or not image_bytes:
        raise ValueError("OCR input must be nonempty bytes")
    if not language or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+_-" for char in language):
        raise ValueError("Invalid OCR language")
    if timeout <= 0 or timeout > 300:
        raise ValueError("OCR timeout must be between 0 and 300 seconds")
    executable = shutil.which("tesseract")
    if executable is None:
        raise RuntimeError("Tesseract is unavailable")
    try:
        result = subprocess.run(
            [executable, "stdin", "stdout", "-l", language],
            input=image_bytes, capture_output=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError("OCR timed out") from error
    except OSError as error:
        raise RuntimeError("Could not start Tesseract") from error
    if result.returncode != 0:
        raise RuntimeError("Tesseract rejected the image")
    return result.stdout.decode("utf-8", errors="replace")
