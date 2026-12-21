import csv
import io
from dataclasses import dataclass, field

from core.models import SourceLocation
from core.parsed_source import ParsedUnit

from ._file_types import CSV_SEPARATORS, csv_delimiters, unicode_encoding
from ._parse_common import ParseBuffer, ParseFailure, parse_xml_events


def _decode(data: bytes) -> str:
    try:
        text = data.decode(unicode_encoding(data))
    except UnicodeError:
        raise ParseFailure("TEXT_ENCODING", "Expected UTF-8 or Unicode with a byte order mark") from None
    if any(not (char.isprintable() or char in "\t\r\n") for char in text):
        raise ParseFailure("TEXT_ENCODING", "Input contains characters outside the supported text profile")
    return text


def parse_txt(data: bytes, location: SourceLocation, output: ParseBuffer):
    for line, text in enumerate(io.StringIO(_decode(data), newline=None), 1):
        value = text.removesuffix("\n")
        if value.strip():
            output.add(ParsedUnit(location, value, line=line))


def _has_multiple_fields(text: str) -> bool:
    for delimiter in CSV_SEPARATORS:
        if delimiter not in text:
            continue
        try:
            reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
            if any(len(row) > 1 for row in reader):
                return True
        except csv.Error:
            continue
    return False


def parse_csv(data: bytes, location: SourceLocation, output: ParseBuffer):
    text = _decode(data)
    # Read a bounded number of logical rows, including complete quoted records.
    # If the prefix is inconclusive, report an issue instead of assigning columns.
    delimiters = csv_delimiters(text, minimum_rows=1, sample_rows=32)
    if len(delimiters) > 1:
        raise ParseFailure("CSV_DIALECT", "CSV delimiter is ambiguous")
    if not delimiters and _has_multiple_fields(text):
        raise ParseFailure("CSV_DIALECT", "Could not determine CSV delimiter")
    delimiter = delimiters[0] if delimiters else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    width = None
    next_line = 1
    try:
        for row, values in enumerate(reader, 1):
            line, next_line = next_line, reader.line_num + 1
            if not values:
                continue
            if width is None:
                width = len(values)
            if len(values) != width:
                raise ParseFailure("PARSE_ERROR", f"Inconsistent CSV column count near line {line}")
            for column, value in enumerate(values, 1):
                output.add(ParsedUnit(location, value, line=line, row=row, column=column))
    except csv.Error:
        raise ParseFailure("PARSE_ERROR", f"Malformed CSV near line {reader.line_num}") from None


@dataclass
class _Element:
    path: tuple[str, ...]
    siblings: dict[str, int] = field(default_factory=dict)
    pending: list[str] = field(default_factory=list)
    line: int = 0
    segment: int = 0


def parse_xml(data: bytes, location: SourceLocation, output: ParseBuffer):
    stack = [_Element(())]

    def flush(element):
        value = "".join(element.pending)
        element.pending.clear()
        if value.strip():
            element.segment += 1
            output.add(ParsedUnit(
                location, value, line=element.line, xml_path=element.path, segment=element.segment,
            ))

    def start(name, attrs, line):
        parent = stack[-1]
        flush(parent)
        index = parent.siblings.get(name, 0) + 1
        parent.siblings[name] = index
        element = _Element((*parent.path, f"{name}[{index}]"))
        stack.append(element)
        for key, value in sorted(attrs.items()):
            output.add(ParsedUnit(location, value, line=line, xml_path=element.path, attribute=key))

    def text(value, line):
        element = stack[-1]
        if not element.pending:
            element.line = line
        element.pending.append(value)

    def end(_name, _line):
        flush(stack.pop())

    parse_xml_events(data, start=start, end=end, text=text)
