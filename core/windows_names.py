"""Shared lexical Windows path rules for input access and output planning."""

import re
import unicodedata


RESULT_DIRECTORY = "Результат_обработки"
_INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\ud800-\udfff]')
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I)


def valid_windows_component(name: str) -> bool:
    stem = name.split(".", 1)[0].rstrip(" ")
    return bool(name and not name.endswith((".", " "))
                and not _INVALID_NAME.search(name) and not _DEVICE.fullmatch(stem))


def windows_name_key(name: str) -> str:
    """Conservative comparison key for proposed paths and existing directory entries."""
    normalized = unicodedata.normalize("NFKC", name).lstrip(" ").rstrip(" .")
    return normalized.casefold().upper()


def utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def valid_output_component(name: str) -> bool:
    normalized = unicodedata.normalize("NFKC", name)
    return (
        valid_windows_component(name) and valid_windows_component(normalized)
        and not normalized.startswith(" ") and utf16_units(name) <= 255
    )
