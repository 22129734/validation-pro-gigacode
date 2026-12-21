"""Deterministic copy proposals for a new version of one case's result package."""

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import PurePosixPath

from .models import Asset, Exception as CaseException, SourceFile, _stable_id
from .vehicle_extraction import is_exact_vin
from .vehicle_linking import CaseLinkage, LinkedDocument
from .windows_names import RESULT_DIRECTORY, utf16_units, valid_output_component, windows_name_key


_VERSION = "grouping-plan/1"
MAX_CASE_PATH_UNITS = 32_750
_VERSION_HEX = 20
_VERSION_PREFIX = "версия_"
_COMMON_DIRECTORY = "Общие_документы"
_NAMES = {"PTS": "ПТС", "STS": "СТС", "CONTRACT": "ДКП", "REGISTRY": "Реестр_имущества"}
_SAFE_SUFFIXES = {
    "text/plain": {"", ".txt"},
    "text/csv": {"", ".csv", ".tsv", ".txt"},
    "application/xml": {"", ".xml", ".txt"},
    "application/pdf": {".pdf"},
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {".xlsx"},
}
_UNSUPPORTED = {"UNSUPPORTED_SOURCE", "FORMAT_UNSUPPORTED", "ADAPTER_UNAVAILABLE"}
_UNREADABLE = {"UNREADABLE_SOURCE", "INPUT_UNREADABLE", "PARSE_ERROR"}


@dataclass(frozen=True)
class PlanEntry:
    source_id: str
    source_path: str
    sha256: str
    document_id: str | None
    kind: str
    action: str
    category: str
    asset_ids: tuple[str, ...]
    destination: str | None = None
    duplicate_of: str | None = None
    reasons: tuple[str, ...] = ()
    same_content_as: str | None = None


@dataclass(frozen=True)
class GroupingPlan:
    case_id: str
    inventory_id: str
    package_path: str
    status: str
    entries: tuple[PlanEntry, ...]
    assets: tuple[Asset, ...]
    inventory_issues: tuple[CaseException, ...]
    blockers: tuple[str, ...] = ()
    algorithm_version: str = field(init=False, default=_VERSION)
    schema_version: int = field(init=False, default=1)
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "id", _stable_id(
            "plan", self.algorithm_version, self.schema_version, self.case_id, self.inventory_id,
            self.package_path, self.status, [asdict(item) for item in self.entries],
            [asdict(item) for item in self.assets], [asdict(item) for item in self.inventory_issues],
            self.blockers,
        ))

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


def _hold_category(reasons: tuple[str, ...]) -> str:
    if _UNSUPPORTED.intersection(reasons):
        return "Неподдерживаемые"
    if _UNREADABLE.intersection(reasons):
        return "Нечитаемые"
    if set(reasons) <= {"INSUFFICIENT_EVIDENCE", "EMPTY_SOURCE", "VIN_MISSING"}:
        return "Неидентифицированные"
    return "Требуют_проверки"


def _input_entry(source: SourceFile, document: LinkedDocument | None, assets: dict[str, Asset]) -> PlanEntry:
    kind = document.document.kind if document is not None else "UNKNOWN"
    asset_ids = tuple(sorted({link.asset_id for link in document.links})) if document is not None else ()
    reasons = tuple(sorted({issue.code for issue in document.issues})) if document is not None else ()
    document_id = document.document.id if document is not None else None
    fields = (source.id, source.relative_path, source.sha256, document_id, kind)
    if document is None:
        reasons = ("EXTRACTION_UNAVAILABLE",)
    elif document.status != "LINKED" or reasons or not asset_ids:
        reasons = reasons or ("NO_APPROVED_LINK",)
    elif kind not in _NAMES or (kind in {"PTS", "STS"} and len(asset_ids) != 1) or not all(
        key in assets and assets[key].case_id == source.case_id and assets[key].kind == "VEHICLE"
        and is_exact_vin(assets[key].key) for key in asset_ids
    ):
        reasons = ("UNSAFE_LINK_TARGET",)
    if reasons:
        return PlanEntry(*fields, "HOLD", _hold_category(reasons), asset_ids, reasons=reasons)
    folder = _COMMON_DIRECTORY
    if kind not in {"CONTRACT", "REGISTRY"} and len(asset_ids) == 1:
        folder = f"ТС_{assets[asset_ids[0]].key}"
    return PlanEntry(*fields, "COPY", folder, asset_ids)


class _Names:
    def __init__(self, path_budget: int):
        self.path_budget = path_budget
        self.used: set[tuple[str, str]] = set()
        self.next_number: dict[tuple[str, str, str], int] = {}

    def assign(self, folder: str, stem: str, extension: str) -> str | None:
        available = min(255, self.path_budget - utf16_units(folder + "/"))
        folder_key = windows_name_key(folder)
        series = folder_key, windows_name_key(stem), windows_name_key(extension)
        number = self.next_number.get(series, 1)
        while True:
            suffix = "" if number == 1 else f"_{number:03d}"
            stem_units = available - utf16_units(suffix + extension)
            if stem_units < 1:
                return None
            # The generated stems in _NAMES consist entirely of BMP characters.
            name = stem[:stem_units] + suffix + extension
            if not valid_output_component(name):
                return None
            key = folder_key, windows_name_key(name)
            number += 1
            if key not in self.used:
                self.used.add(key)
                self.next_number[series] = number
                return f"{folder}/{name}"


def _entries(linkage: CaseLinkage, max_relative_units: int) -> tuple[PlanEntry, ...]:
    sources = sorted(linkage.sources, key=lambda source: (source.relative_path.casefold(), source.relative_path, source.id))
    documents = {item.document.source_ids[0]: item for item in linkage.documents if len(item.document.source_ids) == 1}
    assets = {asset.id: asset for asset in linkage.assets}
    prefix_size = utf16_units(f"{RESULT_DIRECTORY}/{_VERSION_PREFIX}{'0' * _VERSION_HEX}/")
    names = _Names(max_relative_units - prefix_size)
    duplicates = {}
    entries = []
    for source in sources:
        if source.case_id != linkage.case_id:
            raise ValueError("Source outside the selected case")
        entry = _input_entry(source, documents.get(source.id), assets)
        if entry.action == "COPY":
            extension = PurePosixPath(source.relative_path).suffix
            if (
                extension.casefold() not in _SAFE_SUFFIXES.get(source.media_type, ())
                or not valid_output_component(f"x{extension}")
            ):
                entries.append(replace(
                    entry, action="HOLD", category="Требуют_проверки", reasons=("UNSAFE_EXTENSION",),
                ))
                continue
            key = (entry.sha256, entry.kind, entry.category, entry.asset_ids, windows_name_key(extension))
            if key in duplicates:
                entry = replace(entry, action="DUPLICATE", category="Дубликаты", duplicate_of=duplicates[key])
            else:
                destination = names.assign(entry.category, _NAMES[entry.kind], extension)
                if destination is None:
                    entry = replace(entry, action="HOLD", category="Требуют_проверки", reasons=("DESTINATION_TOO_LONG",))
                else:
                    entry = replace(entry, destination=destination)
                    duplicates[key] = entry.source_id
        entries.append(entry)
    representatives: dict[str, PlanEntry] = {}
    for item in entries:
        previous = representatives.get(item.sha256)
        if previous is None or (previous.action != "COPY" and item.action == "COPY"):
            representatives[item.sha256] = item
    return tuple(
        replace(item, same_content_as=representatives[item.sha256].source_id)
        if representatives[item.sha256].source_id != item.source_id else item
        for item in entries
    )


def build_grouping_plan(linkage: CaseLinkage, *, max_relative_units: int = MAX_CASE_PATH_UNITS) -> GroupingPlan:
    entries = _entries(linkage, max_relative_units)
    layout_id = _stable_id(
        "layout", _VERSION, linkage.case_id, linkage.inventory_id, [asdict(item) for item in entries],
    )
    version = _VERSION_PREFIX + layout_id.rsplit("_", 1)[-1][:_VERSION_HEX]
    package = f"{RESULT_DIRECTORY}/{version}"
    paths = set()
    final = []
    for item in entries:
        if item.destination is not None:
            destination = f"{package}/{item.destination}"
            parts = destination.split("/")
            key = tuple(windows_name_key(part) for part in parts)
            if (
                len(parts) != 4 or parts[:2] != [RESULT_DIRECTORY, version]
                or not all(valid_output_component(part) for part in parts)
                or utf16_units(destination) > max_relative_units or key in paths
            ):
                raise ValueError("Grouping destination is outside the package or collides")
            paths.add(key)
            item = replace(item, destination=destination)
        final.append(item)
    review = linkage.status != "LINKED" or any(item.action == "HOLD" for item in final)
    plan = GroupingPlan(
        linkage.case_id, linkage.inventory_id, package, "REVIEW" if review else "READY",
        tuple(final), linkage.assets, linkage.inventory_issues,
    )
    blockers = linkage.case_issues
    if utf16_units(package) > max_relative_units:
        blockers = (*blockers, "DESTINATION_TOO_LONG")
    return block_grouping_plan(plan, *blockers) if blockers else plan


def block_grouping_plan(plan: GroupingPlan, *reasons: str) -> GroupingPlan:
    blockers = tuple(sorted(set(plan.blockers).union(reasons)))
    entries = tuple(
        replace(item, action="HOLD", destination=None, reasons=tuple(sorted(set(item.reasons).union(blockers))))
        if item.destination is not None else item
        for item in plan.entries
    )
    return replace(plan, status="BLOCKED", entries=entries, blockers=blockers)
