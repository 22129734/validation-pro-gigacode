"""Content-based classification for the initial vehicle document types."""

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from itertools import dropwhile, islice

from .models import SourceFile, SourceLocation
from .parsed_source import ParsedSource, ParsedUnit, ParseIssue


_VERSION = "vehicle-classification/1"
_TITLES = {
    "PTS": re.compile(r"паспорт транспортного средства(?: птс)?"),
    "STS": re.compile(r"свидетельство о регистрации транспортного средства(?: стс)?"),
    "CONTRACT": re.compile(r"договор купли продажи (?:транспортн(?:ого средства|ых средств)|автомобиля)(?: дкп)?"),
    "REGISTRY": re.compile(r"реестр транспортных средств"),
}
_DECLARED_TYPES = {"птс": "PTS", "стс": "STS", "дкп": "CONTRACT", "реестр": "REGISTRY"}
_HEADER_MARKS = {"синтетические данные", "учебный образец", "образец"}
_VIN_LABELS = {"vin", "вин", "vin номер", "vin код", "идентификационный номер тс vin"}
_VEHICLE_LABELS = {"код тс", "марка", "модель", "марка и модель", "год", "год выпуска", "госномер",
                   "регистрационный номер", "номер кузова", "номер шасси", "model", "year"}
_TYPE_TAGS = {"category", "type", "document type", "тип документа", "вид документа"}
_CELL_ADDRESS = re.compile(r"([A-Z]+)(\d+)")


@dataclass(frozen=True)
class ClassificationGround:
    rule: str
    location: SourceLocation
    line: int | None
    row: int | None
    column: int | None
    xml_path: tuple[str, ...]
    attribute: str | None
    segment: int | None


@dataclass(frozen=True)
class ClassificationCandidate:
    kind: str
    supported: bool
    grounds: tuple[ClassificationGround, ...]


@dataclass(frozen=True)
class Classification:
    source: SourceFile | None
    kind: str
    status: str
    reason: str
    candidates: tuple[ClassificationCandidate, ...] = ()
    parser_issues: tuple[ParseIssue, ...] = ()
    parser_version: str | None = None
    algorithm_version: str = field(init=False, default=_VERSION)
    schema_version: int = field(init=False, default=1)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


@dataclass(frozen=True)
class RegistryTable:
    sheet: str | None
    header: dict[int | str, ParsedUnit]
    vin_columns: tuple[int | str, ...]
    detail_columns: tuple[int | str, ...]
    rows: tuple[tuple[int, dict[int | str, ParsedUnit]], ...]


def _normalize(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")))


def _title_kind(text: str) -> str | None:
    return next((kind for kind, title in _TITLES.items() if title.fullmatch(text)), None)


def _text_title(text: str) -> str | None:
    if text.lstrip().startswith(("«", "“", "„", '"', "'", ">")):
        return None
    return _title_kind(_normalize(text))


def _ground(rule: str, unit: ParsedUnit) -> ClassificationGround:
    return ClassificationGround(
        rule, unit.location, unit.line, unit.row, unit.column, unit.xml_path, unit.attribute, unit.segment,
    )


def _record(kind, headings, support):
    grounds = headings + ((support,) if support is not None else ())
    return ClassificationCandidate(kind, support is not None, grounds)


def _vehicle_field(text: str) -> bool:
    label, separator, value = text.partition(":")
    if not separator:
        return False
    key = _normalize(label)
    return bool(value.strip()) and (
        key in _VIN_LABELS or key in _VEHICLE_LABELS or re.fullmatch(r"vin позиции \d+", key) is not None
    )


def _opening_titles(lines: list[ParsedUnit]):
    initial = dropwhile(lambda unit: _normalize(unit.text) in _HEADER_MARKS, lines)
    opening = list(islice(initial, 8))
    index = 0
    while index < len(opening):
        first = opening[index]
        kind = _text_title(first.text)
        if kind is not None:
            yield kind, (_ground("OPENING_TITLE", first),)
            index += 1
            continue
        if index + 1 == len(opening):
            return
        second = opening[index + 1]
        kind = _text_title(f"{first.text} {second.text}")
        if kind is None:
            return
        yield kind, (_ground("OPENING_TITLE", first), _ground("OPENING_TITLE", second))
        index += 2


def _text_candidates(units: tuple[ParsedUnit, ...]):
    pages: dict[int | None, list[ParsedUnit]] = {}
    for unit in units:
        if unit.xml_path or unit.column is not None or unit.location.cell is not None:
            continue
        lines = pages.setdefault(unit.location.page, [])
        if unit.location.page is None:
            lines.append(unit)
        else:
            lines.extend(
                replace(unit, line=number, text=line)
                for number, line in enumerate(unit.text.splitlines(), 1) if line.strip()
            )
    for lines in pages.values():
        support = next((_ground("VEHICLE_FIELD", line) for line in lines if _vehicle_field(line.text)), None)
        primary = tuple(_opening_titles(lines))
        for kind, headings in primary:
            yield _record(kind, headings, support)
        if primary and support is not None:
            yield from _additional_titles(lines, {kind for kind, _ in primary})


def _additional_titles(lines, primary):
    for index, line in enumerate(lines):
        kind = _text_title(line.text)
        if kind is None or kind in primary:
            continue
        nearby_field = next((
            _ground("VEHICLE_FIELD", nearby) for nearby in lines[index + 1:index + 5]
            if _vehicle_field(nearby.text)
        ), None)
        if nearby_field is not None:
            yield _record(kind, (_ground("ADDITIONAL_TITLE", line),), nearby_field)


def _xml_tag(name: str) -> str:
    local = name.rsplit("}", 1)[-1].rsplit("[", 1)[0]
    return _normalize(local)


def _xml_candidates(units: tuple[ParsedUnit, ...]):
    fields = [unit for unit in units if len(unit.xml_path) == 2 and unit.attribute is None]
    support = next((
        _ground("VEHICLE_ELEMENT", unit) for unit in fields
        if _xml_tag(unit.xml_path[-1]) in _VIN_LABELS | _VEHICLE_LABELS and unit.text.strip()
    ), None)
    declarations = [unit for unit in fields if _xml_tag(unit.xml_path[-1]) in _TYPE_TAGS]
    declarations.extend(
        unit for unit in units
        if len(unit.xml_path) == 1 and unit.attribute is not None and _xml_tag(unit.attribute) in _TYPE_TAGS
    )
    for unit in declarations:
        name = _normalize(unit.text)
        kind = _title_kind(name) or _DECLARED_TYPES.get(name)
        if kind is not None:
            yield _record(kind, (_ground("XML_DOCUMENT_TYPE", unit),), support)


def registry_tables(units: tuple[ParsedUnit, ...]):
    """Find a VIN header and vehicle columns in the opening rows of each table."""
    tables: dict[str | None, dict[int, dict[int | str, ParsedUnit]]] = {}
    for unit in units:
        if unit.row is not None and unit.column is not None:
            row, column = unit.row, unit.column
        elif unit.location.cell is not None:
            address = _CELL_ADDRESS.fullmatch(unit.location.cell)
            if address is None:
                continue
            column, row_text = address.groups()
            row = int(row_text)
        else:
            continue
        tables.setdefault(unit.location.sheet, {}).setdefault(row, {})[column] = unit
    for sheet, rows in tables.items():
        ordered = tuple(sorted(rows.items()))
        sections = []
        for index, (_, header) in enumerate(ordered):
            if not sections and index >= 5:
                break
            vin = tuple(key for key, unit in header.items() if _normalize(unit.text) in _VIN_LABELS)
            details = tuple(key for key, unit in header.items() if _normalize(unit.text) in _VEHICLE_LABELS)
            if vin and details:
                sections.append((index, header, vin, details))
        for section_index, (index, header, vin, details) in enumerate(sections):
            end = sections[section_index + 1][0] if section_index + 1 < len(sections) else len(ordered)
            yield RegistryTable(sheet, header, vin, details, ordered[index + 1:end])


def _table_candidates(units: tuple[ParsedUnit, ...]):
    for table in registry_tables(units):
        grounds = tuple(_ground("REGISTRY_VIN_COLUMN", table.header[key]) for key in table.vin_columns)
        grounds += (_ground("REGISTRY_VEHICLE_COLUMN", table.header[table.detail_columns[0]]),)
        match = next((
            cells[key] for _, cells in table.rows for key in table.vin_columns
            if key in cells and cells[key].text.strip() and _normalize(cells[key].text) not in _VIN_LABELS
            and any(detail in cells and cells[detail].text.strip() for detail in table.detail_columns)
        ), None)
        support = _ground("REGISTRY_DATA_ROW", match) if match is not None else None
        yield _record("REGISTRY", grounds, support)


def classify_parsed(parsed: ParsedSource) -> Classification:
    """Classify a single file, retaining alternative types and their source positions."""
    grouped = {}
    for detect in (_text_candidates, _xml_candidates, _table_candidates):
        for match in detect(parsed.units):
            grouped.setdefault(match.kind, []).append(match)
    candidates = tuple(
        ClassificationCandidate(kind, any(match.supported for match in matches), tuple(dict.fromkeys(
            ground for match in matches for ground in match.grounds
        )))
        for kind, matches in sorted(grouped.items())
    )
    kind = "UNKNOWN"
    status = "REVIEW"
    if parsed.status in {"UNREADABLE", "UNSUPPORTED"}:
        status, reason = parsed.status, f"{parsed.status}_SOURCE"
    elif parsed.status == "PARTIAL":
        reason = "PARTIAL_SOURCE"
    elif len(candidates) > 1:
        reason = "CONFLICTING_TYPES"
    elif candidates and candidates[0].supported:
        kind, status, reason = candidates[0].kind, "CLASSIFIED", "SUPPORTED_CONTENT"
    else:
        reason = "INSUFFICIENT_EVIDENCE" if parsed.units else "EMPTY_SOURCE"
    return Classification(
        parsed.source, kind, status, reason, candidates, parsed.issues, parsed.parser_version,
    )
