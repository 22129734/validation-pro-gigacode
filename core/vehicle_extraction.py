"""Extract labelled vehicle fields without changing the source values."""

import json
import re
from dataclasses import asdict, dataclass, field, replace

from .classification import _normalize, _VIN_LABELS, _xml_tag, classify_parsed, registry_tables
from .models import EvidenceStatus, SourceFile, SourceLocation, _stable_id
from .parsed_source import ParsedSource, ParsedUnit, ParseIssue


_VERSION = "vehicle-extraction/1"
_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
_SHORT_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{1,16}")
_POSITION_LABEL = re.compile(r"(.+?)\s+позиции\b(.*)", re.IGNORECASE)
_POSITION_NUMBER = re.compile(r"[1-9][0-9]{0,5}")
_VALUE_SEPARATOR = re.compile(r"[:：]")
_XML_VEHICLES = {"vehicle", "transport vehicle", "тс", "транспортное средство"}
_ABSENT = {"нет", "не указан", "не указано", "отсутствует", "нет данных", "n a"}
_ALIASES = {
    "vin": _VIN_LABELS | {"идентификационный номер", "идентификационный номер vin"},
    "id": {"код тс", "идентификатор тс", "vehicle id"},
    "make": {"марка", "марка тс", "make"},
    "model": {"модель", "модель тс", "model"},
    "make_model": {"марка и модель", "марка модель"},
    "year": {"год", "год выпуска", "год изготовления", "year"},
    "registration_plate": {"госномер", "государственный регистрационный знак",
                           "государственный регистрационный номер", "регистрационный номер"},
    "body_number": {"кузов", "номер кузова", "номер кузова кабины прицепа"},
    "chassis_number": {"шасси", "номер шасси", "номер шасси рамы"},
    "pts_number": {"номер птс", "серия и номер птс", "птс номер"},
    "sts_number": {"номер стс", "серия и номер стс", "стс номер"},
    "contract_number": {"номер договора", "номер дкп"},
    "power": {"мощность", "мощность двигателя"},
    "vehicle_type": {"тип тс", "тип транспортного средства"},
    "owner": {"собственник", "владелец"},
}
_FIELD_NAMES = {label: name for name, labels in _ALIASES.items() for label in labels}


@dataclass(frozen=True)
class FieldPosition:
    """Offsets [start, end) index the text of the parsed unit."""

    location: SourceLocation
    start: int
    end: int
    line: int | None = None
    row: int | None = None
    column: int | None = None
    xml_path: tuple[str, ...] = ()
    attribute: str | None = None
    segment: int | None = None


@dataclass(frozen=True)
class RecordScope:
    sheet: str | None = None
    row: int | None = None
    xml_path: tuple[str, ...] = ()
    contract_position: int | None = None
    unresolved_contract_position: str | None = None


_DOCUMENT_SCOPE = RecordScope()


@dataclass(frozen=True)
class FieldObservation:
    name: str
    original: str
    normalized: str | None
    status: EvidenceStatus
    position: FieldPosition
    scope: RecordScope = _DOCUMENT_SCOPE
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "id", _stable_id("observation", _VERSION, self.name, asdict(self.position)))


@dataclass(frozen=True)
class ExtractionIssue:
    code: str
    field_name: str | None = None
    scope: RecordScope | None = None
    observation_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class VehicleExtraction:
    source: SourceFile | None
    kind: str
    status: str
    observations: tuple[FieldObservation, ...] = ()
    issues: tuple[ExtractionIssue, ...] = ()
    parser_issues: tuple[ParseIssue, ...] = ()
    parser_version: str | None = None
    candidate_kinds: tuple[str, ...] = ()
    algorithm_version: str = field(init=False, default=_VERSION)
    schema_version: int = field(init=False, default=1)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


def _status(name: str, value: str) -> EvidenceStatus:
    if not value or value in {"-", "–", "—"} or _normalize(value) in _ABSENT:
        return EvidenceStatus.UNKNOWN
    if name != "vin" or is_exact_vin(value):
        return EvidenceStatus.EXTRACTED
    return EvidenceStatus.PARTIAL if _SHORT_VIN.fullmatch(value) else EvidenceStatus.UNREADABLE


def is_exact_vin(value: str) -> bool:
    return _VIN.fullmatch(value) is not None


def _observe(
    name: str, unit: ParsedUnit, scope: RecordScope, *, start: int = 0,
    end: int | None = None, line: int | None = None,
) -> FieldObservation:
    value = unit.text[start:end]
    offset = len(value) - len(value.lstrip())
    original = value.strip()
    start += offset
    position = FieldPosition(
        unit.location, start, start + len(original), unit.line if line is None else line,
        unit.row, unit.column, unit.xml_path, unit.attribute, unit.segment,
    )
    status = _status(name, original)
    normalized = original if status == EvidenceStatus.EXTRACTED else None
    return FieldObservation(name, original, normalized, status, position, scope)


def _text_observations(units: tuple[ParsedUnit, ...], profile: str):
    for unit in units:
        if unit.xml_path or unit.column is not None or unit.location.cell is not None:
            continue
        offset = 0
        for line, text in enumerate(unit.text.splitlines(keepends=True), 1):
            separator = _VALUE_SEPARATOR.search(text)
            if separator:
                label = text[:separator.start()]
                scope = _DOCUMENT_SCOPE
                position = _POSITION_LABEL.fullmatch(label) if profile == "CONTRACT" else None
                if position:
                    label = position[1]
                    number = position[2].strip()
                    if _POSITION_NUMBER.fullmatch(number):
                        scope = RecordScope(contract_position=int(number))
                    else:
                        scope = RecordScope(unresolved_contract_position=number)
                name = _FIELD_NAMES.get(_normalize(label))
                if name:
                    yield _observe(
                        name, unit, scope, start=offset + separator.end(), end=offset + len(text),
                        line=line if unit.location.page is not None else unit.line,
                    )
            offset += len(text)


def _xml_observations(units: tuple[ParsedUnit, ...], profile: str):
    for unit in units:
        if not unit.xml_path:
            continue
        if unit.attribute is None:
            label = _xml_tag(unit.xml_path[-1])
            parent = unit.xml_path[:-1]
        else:
            label = _xml_tag(unit.attribute)
            parent = unit.xml_path
        name = _FIELD_NAMES.get(label)
        if name is None or not parent:
            continue
        if _xml_tag(parent[-1]) in _XML_VEHICLES and profile in {"REGISTRY", "CONTRACT"}:
            yield _observe(name, unit, RecordScope(xml_path=parent))
        elif len(parent) == 1:
            yield _observe(name, unit, _DOCUMENT_SCOPE)


def _table_observations(units: tuple[ParsedUnit, ...]):
    for table in registry_tables(units):
        columns = {
            key: _FIELD_NAMES[_normalize(unit.text)] for key, unit in table.header.items()
            if _normalize(unit.text) in _FIELD_NAMES
        }
        for row, cells in table.rows:
            keys = [key for key in columns if key in cells]
            if not any(cells[key].text.strip() for key in keys):
                continue
            scope = RecordScope(sheet=table.sheet, row=row)
            for key in keys:
                yield _observe(columns[key], cells[key], scope)


def _check_observations(
    observations: tuple[FieldObservation, ...],
) -> tuple[tuple[FieldObservation, ...], tuple[ExtractionIssue, ...]]:
    groups: dict[RecordScope, dict[str, list[FieldObservation]]] = {}
    for observation in observations:
        groups.setdefault(observation.scope, {}).setdefault(observation.name, []).append(observation)
    scopes = [scope for scope in groups if scope != _DOCUMENT_SCOPE]
    if not scopes or "vin" in groups.get(_DOCUMENT_SCOPE, {}):
        scopes.append(_DOCUMENT_SCOPE)
    issues = []
    review_status = {}
    for scope in scopes:
        vins = groups.get(scope, {}).get("vin", ())
        if not vins:
            issues.append(ExtractionIssue("VIN_MISSING", "vin", scope))
        for vin in vins:
            issue = {
                EvidenceStatus.UNKNOWN: "VIN_MISSING",
                EvidenceStatus.PARTIAL: "VIN_PARTIAL",
                EvidenceStatus.UNREADABLE: "VIN_INVALID",
            }.get(vin.status)
            if issue:
                issues.append(ExtractionIssue(issue, "vin", scope, (vin.id,)))
    for scope, fields in groups.items():
        if scope.unresolved_contract_position is not None:
            ids = tuple(item.id for candidates in fields.values() for item in candidates)
            issues.append(ExtractionIssue("CONTRACT_POSITION_INVALID", scope=scope, observation_ids=ids))
            for candidates in fields.values():
                for item in candidates:
                    if item.status == EvidenceStatus.EXTRACTED:
                        review_status[item.id] = EvidenceStatus.PARTIAL
        for name, candidates in fields.items():
            claims = [item for item in candidates if item.status != EvidenceStatus.UNKNOWN]
            absent = [item for item in candidates if item.status == EvidenceStatus.UNKNOWN]
            if name != "vin" and absent:
                issues.append(ExtractionIssue("FIELD_MISSING", name, scope, tuple(item.id for item in absent)))
            stated_absences = [item for item in absent if item.original]
            if len({item.original for item in claims}) > 1 or (name == "vin" and claims and stated_absences):
                ids = tuple(item.id for item in (*claims, *stated_absences))
                for item in claims:
                    if item.status == EvidenceStatus.EXTRACTED:
                        review_status[item.id] = EvidenceStatus.CONFLICT
                code = "VIN_CONFLICT" if name == "vin" else "FIELD_CONFLICT"
                issues.append(ExtractionIssue(code, name, scope, ids))
    reviewed = tuple(
        replace(item, status=review_status[item.id], normalized=None) if item.id in review_status else item
        for item in observations
    )
    return reviewed, tuple(issues)


def extract_parsed(parsed: ParsedSource) -> VehicleExtraction:
    """Return observed vehicle values and issues for a single parsed case file."""
    classified = classify_parsed(parsed)
    candidate_kinds = tuple(candidate.kind for candidate in classified.candidates)
    issues = ()
    profile = classified.kind
    if profile == "UNKNOWN":
        issues = (ExtractionIssue(classified.reason),)
        if len(classified.candidates) != 1 or classified.status != "REVIEW":
            return VehicleExtraction(
                parsed.source, classified.kind, classified.status, issues=issues,
                parser_issues=parsed.issues, parser_version=parsed.parser_version, candidate_kinds=candidate_kinds,
            )
        profile = classified.candidates[0].kind
    observations = (
        *_text_observations(parsed.units, profile),
        *_xml_observations(parsed.units, profile),
        *_table_observations(parsed.units),
    )
    findings, findings_issues = _check_observations(observations)
    issues += findings_issues
    return VehicleExtraction(
        parsed.source, classified.kind, "REVIEW" if issues else "EXTRACTED",
        findings, issues, parsed.issues, parsed.parser_version, candidate_kinds,
    )
