"""Optional PDF text extraction with a bounded worker lifetime."""

import io
import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version

from core.models import SourceLocation
from core.parsed_source import ParsedUnit, ParseIssue

from ._parse_common import MAX_BYTES, MAX_TEXT, ParseBuffer, ParseFailure
from ._pdf_limits import limit_worker_memory


_MIN_VERSION = (7, 4, 0)
_MAX_PAGES = 200
_TIMEOUT = 15


def pdf_version() -> str:
    try:
        installed = version("pypdf")
    except PackageNotFoundError:
        raise ParseFailure("ADAPTER_UNAVAILABLE", "PDF requires a local pypdf 7.4.0 or later") from None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\.post\d+)?", installed)
    if not match or tuple(map(int, match.groups())) < _MIN_VERSION:
        raise ParseFailure("ADAPTER_UNAVAILABLE", "Installed pypdf predates required reading safeguards")
    return installed


def parse_pdf(data: bytes, location: SourceLocation, output: ParseBuffer) -> str:
    installed = pdf_version()
    try:
        worker = subprocess.run(
            [sys.executable, "-B", "-E", "-m", "adapters._parse_pdf"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        raise ParseFailure("LIMIT_EXCEEDED", "PDF parsing exceeded the time limit") from None
    except OSError:
        raise ParseFailure("ADAPTER_UNAVAILABLE", "Could not start the PDF worker") from None
    if worker.returncode != 0:
        raise ParseFailure("PARSE_ERROR", "PDF worker could not read the file")
    try:
        result = json.loads(worker.stdout)
    except ValueError:
        raise ParseFailure("PARSE_ERROR", "PDF worker returned an invalid response") from None
    if isinstance(result, dict) and result.keys() == {"code", "message"} and all(
        isinstance(value, str) for value in result.values()
    ):
        raise ParseFailure(result["code"], result["message"])
    pages = result.get("pages") if isinstance(result, dict) else None
    if not isinstance(pages, list) or len(pages) > _MAX_PAGES or any(
        text is not None and not isinstance(text, str) for text in pages
    ):
        raise ParseFailure("PARSE_ERROR", "PDF worker returned an invalid response")
    for page, text in enumerate(pages, 1):
        origin = replace(location, page=page)
        if text is not None:
            output.add(ParsedUnit(origin, text))
        else:
            output.issue(ParseIssue("NO_TEXT_LAYER", "Page has no extracted text", origin))
    return f"pypdf/{installed}"


def _read_pages(data: bytes) -> list[str | None]:
    pdf_version()
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ParseFailure("ADAPTER_UNAVAILABLE", "Could not load the local pypdf adapter") from None
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ParseFailure("ENCRYPTED", "PDF requires a password")
        if len(reader.pages) > _MAX_PAGES:
            raise ParseFailure("LIMIT_EXCEEDED", "PDF page count exceeds the limit")
        pages = []
        remaining = MAX_TEXT
        for page in reader.pages:
            text = page.extract_text()
            remaining -= len(text)
            if remaining < 0:
                raise ParseFailure("LIMIT_EXCEEDED", "PDF extracted text exceeds the limit")
            pages.append(text if text.strip() else None)
        return pages
    except ParseFailure:
        raise
    except Exception:
        raise ParseFailure("PARSE_ERROR", "Malformed or unreadable PDF") from None


def _worker():
    try:
        try:
            limit_worker_memory()
        except (OSError, ImportError, ValueError):
            raise ParseFailure("ADAPTER_UNAVAILABLE", "Could not apply PDF worker resource limits") from None
        data = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ParseFailure("LIMIT_EXCEEDED", "PDF input exceeds the size limit")
        result = {"pages": _read_pages(data)}
    except ParseFailure as error:
        result = {"code": error.code, "message": str(error)}
    print(json.dumps(result))


if __name__ == "__main__":
    _worker()
