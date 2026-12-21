import io
import re
import warnings
from dataclasses import replace
from datetime import date, time
from zipfile import ZipFile

from core.models import SourceLocation
from core.parsed_source import ParsedUnit, ParseIssue

from ._parse_common import ParseBuffer, ParseFailure, parse_xml_events
from .zip_access import ZipLimits, ZipRejected, inspect_zip


_LIMITS = ZipLimits(entries=1024, file_bytes=4 * 1024**2, total_bytes=16 * 1024**2, seconds=15)
_MAX_ROWS, _MAX_COLS, _MAX_SHEETS = 5000, 256, 32
_MAX_GRID = 1_000_000
_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
_OVERRIDE = "{http://schemas.openxmlformats.org/package/2006/content-types}Override"
_XML_RELATIONS = (
    "/officeDocument", "/worksheet", "/chartsheet", "/sharedStrings", "/styles", "/theme",
)
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")


def _column(label: str) -> int:
    result = 0
    for letter in label:
        result = result * 26 + ord(letter) - ord("A") + 1
    return result


def _check_xml_part(data: bytes):
    row, column, sheets = 0, 0, 0

    def start(name, attrs, _line):
        nonlocal row, column, sheets
        if name == _REL and attrs.get("Type", "").endswith(_XML_RELATIONS):
            if not attrs.get("Target", "").lower().endswith(".xml"):
                raise ParseFailure("PARSE_ERROR", "XLSX sheet relationship does not target an XML part")
        if name == _OVERRIDE and attrs.get("ContentType", "").endswith(("+xml", "/xml")):
            if not attrs.get("PartName", "").lower().endswith((".xml", ".rels")):
                raise ParseFailure("PARSE_ERROR", "XLSX declares XML under an unsupported part name")
        if name == _SHEET + "sheet":
            sheets += 1
            if sheets > _MAX_SHEETS:
                raise ParseFailure("LIMIT_EXCEEDED", "XLSX sheet count exceeds the limit")
        if name == _SHEET + "row":
            number = attrs.get("r")
            if number is not None and not re.fullmatch(r"[1-9][0-9]{0,6}", number):
                raise ParseFailure("PARSE_ERROR", "Invalid XLSX row coordinate")
            next_row = int(number) if number is not None else row + 1
            if next_row <= row:
                raise ParseFailure("PARSE_ERROR", "XLSX row coordinates must increase")
            row, column = next_row, 0
            if row > _MAX_ROWS:
                raise ParseFailure("LIMIT_EXCEEDED", "XLSX row coordinate exceeds the limit")
        elif name == _SHEET + "c":
            address = attrs.get("r")
            if address is not None:
                match = _CELL.fullmatch(address)
                if match is None or int(match[2]) != row:
                    raise ParseFailure("PARSE_ERROR", "Invalid XLSX cell coordinate")
                next_column = _column(match[1])
            else:
                next_column = column + 1
            if next_column <= column:
                raise ParseFailure("PARSE_ERROR", "XLSX column coordinates must increase")
            column = next_column
            if column > _MAX_COLS:
                raise ParseFailure("LIMIT_EXCEEDED", "XLSX column coordinate exceeds the limit")

    parse_xml_events(data, start=start)


def _verify_workbook(source: io.BytesIO):
    try:
        members = inspect_zip(source, limits=_LIMITS)
    except ZipRejected as error:
        raise ParseFailure("ZIP_REJECTED", str(error)) from None
    source.seek(0)
    with ZipFile(source) as package:
        for member in members:
            if not member.ancestors and not member.directory and member.path.lower().endswith((".xml", ".rels")):
                _check_xml_part(package.read(member.path))
    source.seek(0)


def parse_xlsx(data: bytes, location: SourceLocation, output: ParseBuffer) -> str:
    try:
        import openpyxl
        from openpyxl.xml.functions import iterparse
    except ImportError:
        raise ParseFailure("ADAPTER_UNAVAILABLE", "XLSX requires local openpyxl and defusedxml") from None
    if not iterparse.__module__.startswith("defusedxml."):
        raise ParseFailure("ADAPTER_UNAVAILABLE", "The local openpyxl XML safety backend is unavailable")
    try:
        with io.BytesIO(data) as source, warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            _verify_workbook(source)
            book = openpyxl.load_workbook(
                source, read_only=True, data_only=False, keep_links=False, keep_vba=False,
            )
            try:
                _read_workbook(book, location, output)
            finally:
                book.close()
    except ParseFailure:
        raise
    except Exception:
        raise ParseFailure("PARSE_ERROR", "Malformed or unreadable XLSX workbook") from None
    return f"openpyxl/{openpyxl.__version__}"


def _read_workbook(book, location: SourceLocation, output: ParseBuffer):
    if len(book.worksheets) > _MAX_SHEETS:
        raise ParseFailure("LIMIT_EXCEEDED", "XLSX sheet count exceeds the limit")
    visited = 0
    for sheet in book.worksheets:
        # Declared dimensions can be inaccurate. XML coordinates were checked above.
        sheet.reset_dimensions()
        for row in sheet.iter_rows():
            visited += len(row)
            if visited > _MAX_GRID:
                raise ParseFailure("LIMIT_EXCEEDED", "XLSX worksheet grid exceeds the limit")
            for cell in row:
                if cell.value is None:
                    continue
                origin = replace(location, sheet=sheet.title, cell=cell.coordinate)
                if cell.data_type in ("f", "e"):
                    code = "FORMULA_SKIPPED" if cell.data_type == "f" else "CELL_ERROR"
                    output.issue(ParseIssue(code, "Spreadsheet cell has no verified value", origin))
                    continue
                value = cell.value
                text = value.isoformat() if isinstance(value, (date, time)) else str(value)
                output.add(ParsedUnit(origin, text))
