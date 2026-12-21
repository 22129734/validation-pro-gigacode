"""Bounded page-level PDF splitting into in-memory derived copies."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from ._parse_common import MAX_BYTES, ParseFailure
from ._parse_pdf import _MAX_PAGES, pdf_version


@dataclass(frozen=True)
class PageMap:
    output_index: int
    source_page: int


@dataclass(frozen=True)
class SplitPage:
    output_index: int
    source_page: int
    data: bytes


@dataclass(frozen=True)
class SplitResult:
    status: str
    source_sha256: str
    parser_version: str | None = None
    pages: tuple[SplitPage, ...] = ()
    page_map: tuple[PageMap, ...] = ()
    issues: tuple[tuple[str, str, int | None], ...] = ()


def split_pdf_pages(
    data: bytes, *, expected_sha256: str | None = None,
    max_pages: int = _MAX_PAGES, max_output_bytes: int = MAX_BYTES,
) -> SplitResult:
    """Split each source page into a derived one-page PDF in memory."""
    digest = hashlib.sha256(data).hexdigest() if isinstance(data, bytes) else ""
    if not isinstance(data, bytes) or not data:
        return SplitResult("UNREADABLE", digest, issues=(("INPUT_INVALID", "PDF input must be nonempty bytes", None),))
    if len(data) > MAX_BYTES:
        return SplitResult("UNREADABLE", digest, issues=(("LIMIT_EXCEEDED", "PDF input exceeds the size limit", None),))
    if expected_sha256 is not None and digest != expected_sha256:
        return SplitResult("UNREADABLE", digest, issues=(("ENTRY_CHANGED", "PDF hash changed before splitting", None),))
    if max_pages <= 0 or max_pages > _MAX_PAGES or max_output_bytes <= 0:
        raise ValueError("Invalid PDF split limits")
    try:
        installed = pdf_version()
        from pypdf import PdfReader, PdfWriter
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            return SplitResult("UNREADABLE", digest, f"pypdf/{installed}", issues=(("ENCRYPTED", "PDF requires a password", None),))
        count = len(reader.pages)
        if count > max_pages:
            return SplitResult("UNREADABLE", digest, f"pypdf/{installed}", issues=(("LIMIT_EXCEEDED", "PDF page count exceeds the limit", None),))
        pages: list[SplitPage] = []
        total = 0
        for source_page, page in enumerate(reader.pages, 1):
            writer = PdfWriter()
            writer.add_page(page)
            output = io.BytesIO()
            writer.write(output)
            rendered = output.getvalue()
            total += len(rendered)
            if total > max_output_bytes:
                return SplitResult("UNREADABLE", digest, f"pypdf/{installed}", issues=(("LIMIT_EXCEEDED", "Split PDF output exceeds the size limit", source_page),))
            pages.append(SplitPage(len(pages) + 1, source_page, rendered))
        mapping = tuple(PageMap(page.output_index, page.source_page) for page in pages)
        return SplitResult("SPLIT", digest, f"pypdf/{installed}", tuple(pages), mapping)
    except ParseFailure as error:
        return SplitResult("UNSUPPORTED", digest, issues=((error.code, str(error), None),))
    except (ImportError, OSError):
        return SplitResult("UNSUPPORTED", digest, issues=(("ADAPTER_UNAVAILABLE", "Local pypdf adapter is unavailable", None),))
    except Exception:
        return SplitResult("UNREADABLE", digest, issues=(("PARSE_ERROR", "Malformed or unreadable PDF", None),))
