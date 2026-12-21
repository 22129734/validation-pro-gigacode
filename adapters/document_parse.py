"""Read one case file and produce provenance-preserving text or cell records."""

import hashlib
import io
import os
from pathlib import PurePosixPath

from core.models import SourceFile, SourceLocation
from core.parsed_source import ParsedSource, ParseIssue

from ._file_types import XLSX_MEDIA_TYPE, detect_type
from ._parse_common import MAX_BYTES, ParseBuffer, ParseFailure
from ._parse_pdf import parse_pdf
from ._parse_text import parse_csv, parse_txt, parse_xml
from ._parse_xlsx import parse_xlsx
from .case_access import CaseDirectory, UnsafeCasePath, _split_relative, open_case


_TEXT_TYPES = {".txt": "text/plain", ".csv": "text/csv", ".xml": "application/xml"}
_TEXT_PARSERS = {
    "text/plain": ("txt/1", parse_txt),
    "text/csv": ("csv/1", parse_csv),
    "application/xml": ("xml/1", parse_xml),
}
_OPTIONAL_PARSERS = {"application/pdf": parse_pdf, XLSX_MEDIA_TYPE: parse_xlsx}
_UNSUPPORTED = {"FORMAT_UNSUPPORTED", "ADAPTER_UNAVAILABLE"}


def _failure(code: str, message: str, source: SourceFile | None = None) -> ParsedSource:
    status = "UNSUPPORTED" if code in _UNSUPPORTED else "UNREADABLE"
    return ParsedSource(source, status, issues=(ParseIssue(code, message),))


def parse_bytes(
    data: bytes, case_id: str, relative: str, *, expected_sha256: str | None = None,
) -> ParsedSource:
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    path = "/".join(_split_relative(relative))
    if len(data) > MAX_BYTES:
        if expected_sha256 is not None:
            return _failure("INPUT_UNREADABLE", "The file exceeds the parser limit and its current hash could not be verified")
        return _failure("LIMIT_EXCEEDED", "Input exceeds the parser size limit")
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        return _failure("ENTRY_CHANGED", "The file content changed after inventory")
    media = detect_type(io.BytesIO(data), len(data))
    if media in (None, "text/plain"):
        media = _TEXT_TYPES.get(PurePosixPath(path).suffix.lower(), media)
    source = SourceFile(case_id, path, digest, media or "application/octet-stream")
    location = SourceLocation(source.id)
    output = ParseBuffer()
    try:
        if media in _TEXT_PARSERS:
            parser_version, parser = _TEXT_PARSERS[media]
            parser(data, location, output)
        elif media in _OPTIONAL_PARSERS:
            parser_version = _OPTIONAL_PARSERS[media](data, location, output)
        else:
            return _failure("FORMAT_UNSUPPORTED", "No text parser for the detected format", source)
    except ParseFailure as error:
        return _failure(error.code, str(error), source)
    if output.issues:
        status = "PARTIAL" if output.units else "UNREADABLE"
    else:
        status = "PARSED" if output.units else "EMPTY"
    return ParsedSource(source, status, parser_version, tuple(output.units), tuple(output.issues))


def parse_case_file(
    root: str | os.PathLike[str], relative: str | os.PathLike[str], case_id: str,
) -> ParsedSource:
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    try:
        with open_case(root) as case:
            return parse_open_case_file(case, relative, case_id)
    except (OSError, UnsafeCasePath, NotImplementedError):
        return _failure("INPUT_UNREADABLE", "Could not read the selected case file")


def parse_open_case_file(
    case: CaseDirectory, relative: str | os.PathLike[str], case_id: str, *, expected_sha256: str | None = None,
) -> ParsedSource:
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    try:
        with case.open_file(relative) as source:
            data = source.read(MAX_BYTES + 1)
    except (OSError, UnsafeCasePath, NotImplementedError):
        return _failure("INPUT_UNREADABLE", "Could not read the selected case file")
    return parse_bytes(data, case_id, os.fspath(relative), expected_sha256=expected_sha256)
