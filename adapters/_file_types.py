"""Bounded format detection for an already opened binary input."""

import codecs
import csv
import io
import re
from typing import BinaryIO

from ._zip_layout import ZIP_START, ZipRejected, read_directory


_SAMPLE_BYTES = 64 * 1024
_MAX_ZIP_DIRECTORY = 1024 * 1024
_MAX_ZIP_ENTRIES = 2048
_ZIP = "application/zip"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_SEPARATORS = (",", ";", "\t")
_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
    (b"II+\x00", "image/tiff"),
    (b"MM\x00+", "image/tiff"),
)


def _zip_members(source: BinaryIO, size: int) -> set[bytes]:
    try:
        _, records = read_directory(
            source, size, max_bytes=_MAX_ZIP_DIRECTORY, max_entries=_MAX_ZIP_ENTRIES,
        )
    except ZipRejected:
        return set()
    names = {record.name.lower() for record in records}
    return names if len(names) == len(records) else set()


def is_zip_type(media_type: str | None) -> bool:
    return media_type in {_ZIP, _DOCX, XLSX_MEDIA_TYPE}


def _zip_type(source: BinaryIO, size: int) -> str:
    names = _zip_members(source, size)
    if (
        not {b"[content_types].xml", b"_rels/.rels"} <= names
        or any(name.endswith(b"/vbaproject.bin") for name in names)
    ):
        return _ZIP
    word, excel = b"word/document.xml" in names, b"xl/workbook.xml" in names
    if word != excel:
        return _DOCX if word else XLSX_MEDIA_TYPE
    return _ZIP


def csv_delimiters(
    text: str, *, minimum_rows: int = 2, sample_rows: int | None = None,
) -> tuple[str, ...]:
    plausible = []
    for delimiter in CSV_SEPARATORS:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        width, rows = None, 0
        consistent = True
        try:
            for row in reader:
                if not row:
                    continue
                if width is None:
                    width = len(row)
                if width < 2 or len(row) != width:
                    consistent = False
                    break
                rows += 1
                if rows == sample_rows:
                    break
        except csv.Error:
            continue
        if consistent and rows >= minimum_rows:
            plausible.append(delimiter)
    return tuple(plausible)


def unicode_encoding(sample: bytes) -> str:
    if sample.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    return "utf-8-sig"


def _text_type(sample: bytes, *, complete: bool) -> str | None:
    if not sample or sample.startswith((b"MZ", b"\x7fELF")):
        return None
    encoding = unicode_encoding(sample)
    try:
        text = codecs.getincrementaldecoder(encoding)().decode(sample, final=complete)
    except UnicodeError:
        return None
    if not text.strip() or any(not (char.isprintable() or char in "\t\r\n") for char in text):
        return None
    prefix = text.lstrip()
    if re.match(r"(?i)(?:<!doctype\s+html\b|<html\b|<head\b|<body\b)", prefix):
        return "text/html"
    if re.match(r"<\?xml\b|<[^\W\d][\w:.-]*(?:[\s/>])", prefix):
        return "application/xml"
    rows = text if complete else text[:text.rfind("\n") + 1]
    return "text/csv" if len(csv_delimiters(rows)) == 1 else "text/plain"


def detect_type(source: BinaryIO, size: int) -> str | None:
    sample = source.read(_SAMPLE_BYTES)
    if re.match(rb"%PDF-[12]\.[0-9]", sample):
        return "application/pdf"
    if sample.startswith(ZIP_START):
        return _zip_type(source, size)
    for signature, media_type in _SIGNATURES:
        if sample.startswith(signature):
            return media_type
    if len(sample) >= 16 and sample[:4] == b"RIFF" and sample[8:12] == b"WEBP":
        return "image/webp"
    if len(sample) >= 14 and sample[:2] == b"BM":
        declared_size = int.from_bytes(sample[2:6], "little")
        pixel_offset = int.from_bytes(sample[10:14], "little")
        if 14 <= pixel_offset <= declared_size <= size:
            return "image/bmp"
    return _text_type(sample, complete=len(sample) == size)
