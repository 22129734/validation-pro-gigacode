"""Conservative document-to-vehicle links within a single inventoried case."""

import json
from dataclasses import asdict, dataclass, field
from typing import Mapping

from .models import Asset, Document, EvidenceStatus, Exception as CaseException, Manifest, SourceFile
from .vehicle_extraction import FieldObservation, RecordScope, VehicleExtraction, is_exact_vin


_VERSION = "vehicle-linking/1"
_IDENTITY_DOCUMENTS = {"PTS", "STS"}
_SUPPORTED = _IDENTITY_DOCUMENTS | {"CONTRACT", "REGISTRY"}
_COMPARABLE = {"make", "model", "make_model", "year", "body_number", "chassis_number"}
_BLOCKING_INVENTORY = {
    "ROOT_UNAVAILABLE", "ENTRY_CHANGED", "DIRECTORY_UNREADABLE", "DIRECTORY_LIMIT",
    "SCAN_LIMIT", "FILE_UNREADABLE", "FILE_LIMIT", "LINK_LIMIT",
}
_CHANGED_INPUT = {"ENTRY_CHANGED", "INPUT_UNREADABLE"}


@dataclass(frozen=True)
class LinkIssue:
    code: str
    scope: RecordScope | None = None
    observation_ids: tuple[str, ...] = ()
    candidate_asset_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class DocumentLink:
    asset_id: str
    scope: RecordScope
    vin_observation_ids: tuple[str, ...]


@dataclass(frozen=True)
class LinkedDocument:
    document: Document
    status: str
    links: tuple[DocumentLink, ...]
    observations: tuple[FieldObservation, ...]
    issues: tuple[LinkIssue, ...]


@dataclass(frozen=True)
class CaseLinkage:
    case_id: str
    inventory_id: str
    status: str
    sources: tuple[SourceFile, ...]
    assets: tuple[Asset, ...]
    documents: tuple[LinkedDocument, ...]
    inventory_issues: tuple[CaseException, ...]
    case_issues: tuple[str, ...] = ()
    algorithm_version: str = field(init=False, default=_VERSION)
    schema_version: int = field(init=False, default=1)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


@dataclass(frozen=True)
class _Record:
    scope: RecordScope
    vin: str
    vin_ids: tuple[str, ...]
    observations: tuple[FieldObservation, ...]


@dataclass(frozen=True)
class _DocumentInput:
    document: Document
    observations: tuple[FieldObservation, ...] = ()
    records: tuple[_Record, ...] = ()
    issues: tuple[LinkIssue, ...] = ()
    registry_candidate: bool = False


def _read_document(source: SourceFile, extracted: VehicleExtraction | None) -> _DocumentInput:
    if extracted is None:
        document = Document((source.id,), "UNKNOWN", _VERSION)
        return _DocumentInput(document, issues=(LinkIssue("EXTRACTION_UNAVAILABLE"),))
    if (
        (extracted.source is not None and extracted.source.id != source.id)
        or (extracted.source is None and extracted.observations)
        or any(item.position.location.source_id != source.id for item in extracted.observations)
        or len({item.id for item in extracted.observations}) != len(extracted.observations)
    ):
        document = Document((source.id,), "UNKNOWN", _VERSION)
        return _DocumentInput(document, issues=(LinkIssue("SOURCE_MISMATCH"),))
    document = Document((source.id,), extracted.kind, _VERSION)
    registry_candidate = extracted.kind == "REGISTRY" or "REGISTRY" in extracted.candidate_kinds
    issues = [LinkIssue(issue.code, issue.scope, issue.observation_ids) for issue in extracted.issues]
    issues.extend(LinkIssue(issue.code) for issue in extracted.parser_issues)
    if (
        extracted.kind not in _SUPPORTED or extracted.status not in {"REVIEW", "EXTRACTED"}
        or any(issue.scope is None for issue in issues)
    ):
        return _DocumentInput(
            document, extracted.observations, issues=tuple(issues) or (LinkIssue("DOCUMENT_UNSUPPORTED"),),
            registry_candidate=registry_candidate,
        )
    grouped = {}
    for item in extracted.observations:
        grouped.setdefault(item.scope, []).append(item)
    blocked = {issue.scope for issue in issues}
    records = []
    for scope, fields in grouped.items():
        if scope in blocked:
            continue
        vins = [item for item in fields if item.name == "vin"]
        if not vins:
            # Unnumbered contract fields can describe the contract as a whole.
            if extracted.kind != "CONTRACT" or scope != RecordScope():
                issues.append(LinkIssue("VIN_MISSING", scope))
            continue
        first = vins[0].original
        if (
            scope.unresolved_contract_position is not None or not is_exact_vin(first)
            or any(item.status != EvidenceStatus.EXTRACTED or item.normalized != first
                   or item.original != first for item in vins)
        ):
            issues.append(LinkIssue("VIN_UNRESOLVED", scope, tuple(item.id for item in vins)))
            continue
        records.append(_Record(scope, first, tuple(item.id for item in vins), tuple(fields)))
    if not records and not issues:
        issues.append(LinkIssue("VIN_MISSING"))
    return _DocumentInput(document, extracted.observations, tuple(records), tuple(issues), registry_candidate)


def _confirmed_values(record: _Record, names: set[str]) -> dict[str, set[str]]:
    values = {}
    for item in record.observations:
        if item.name in names and item.status == EvidenceStatus.EXTRACTED and item.normalized:
            values.setdefault(item.name, set()).add(item.normalized.casefold() if item.name != "id" else item.normalized)
    return values


def _roster_conflicts(registry: tuple[_DocumentInput, ...]) -> set[str]:
    blocked = set()
    vins_by_code = {}
    codes_by_vin = {}
    for item in registry:
        conflict_ids = {observation_id for issue in item.issues if issue.code == "VIN_CONFLICT"
                        for observation_id in issue.observation_ids}
        claims = {}
        codes = {}
        for obs in item.observations:
            if obs.name == "vin" and is_exact_vin(obs.original):
                claims.setdefault(obs.scope, set()).add(obs.original)
                if obs.id in conflict_ids:
                    blocked.add(obs.original)
            elif obs.name == "id" and obs.status != EvidenceStatus.UNKNOWN and obs.original:
                codes.setdefault(obs.scope, set()).add(obs.original)
        seen = set()
        for scope, vins in claims.items():
            blocked.update(seen & vins)
            seen.update(vins)
            if len(vins) > 1:
                blocked.update(vins)
            for code in codes.get(scope, ()):
                vins_by_code.setdefault(code, set()).update(vins)
                for vin in vins:
                    codes_by_vin.setdefault(vin, set()).add(code)
    for vins in vins_by_code.values():
        if len(vins) > 1:
            blocked.update(vins)
    blocked.update(vin for vin, codes in codes_by_vin.items() if len(codes) > 1)
    return blocked


def _anchors(documents: tuple[_DocumentInput, ...]):
    registry = tuple(item for item in documents if item.registry_candidate)
    anchor_docs = registry or tuple(item for item in documents if item.document.kind in _IDENTITY_DOCUMENTS)
    records_by_vin: dict[str, list[_Record]] = {}
    for item in anchor_docs:
        for record in item.records:
            records_by_vin.setdefault(record.vin, []).append(record)

    blocked = _roster_conflicts(registry)
    details_by_vin = {}
    for vin, records in records_by_vin.items():
        merged = {}
        for record in records:
            for name, values in _confirmed_values(record, _COMPARABLE).items():
                merged.setdefault(name, set()).update(values)
        if any(len(values) > 1 for values in merged.values()):
            blocked.add(vin)
        details_by_vin[vin] = merged
    return details_by_vin, blocked, bool(registry)


def _incompatible_fields(values, anchor_fields):
    return {name for name, observed in values.items()
            if name in anchor_fields and observed.isdisjoint(anchor_fields[name])}


def _cross_document_conflicts(inputs, details, anchors):
    values_by_vin = {}
    for item in inputs:
        for record in item.records:
            if record.vin not in anchors:
                continue
            anchor_fields = details[record.vin]
            values = _confirmed_values(record, _COMPARABLE)
            if _incompatible_fields(values, anchor_fields):
                continue
            for name, observed in values.items():
                if name not in anchor_fields:
                    values_by_vin.setdefault(record.vin, {}).setdefault(name, set()).update(observed)
    return {vin: {name for name, values in fields.items() if len(values) > 1}
            for vin, fields in values_by_vin.items()}


def _document_links(
    item: _DocumentInput, details: dict, withheld: set[str], assets: dict[str, Asset], roster: bool,
    snapshot_complete: bool, contradictions: dict[str, set[str]],
) -> LinkedDocument:
    links = []
    issues = list(item.issues)
    if not snapshot_complete:
        issues.append(LinkIssue("INVENTORY_INCOMPLETE"))
    else:
        for record in item.records:
            vin = record.vin
            if vin in withheld:
                issues.append(LinkIssue("AMBIGUOUS_VIN", record.scope, record.vin_ids))
                continue
            asset = assets.get(vin)
            if asset is None:
                code = "VIN_NOT_IN_REGISTRY" if roster else "NO_IDENTITY_SOURCE"
                issues.append(LinkIssue(code, record.scope, record.vin_ids))
                continue
            values = _confirmed_values(record, _COMPARABLE)
            incompatible = _incompatible_fields(values, details[vin])
            if incompatible:
                ids = record.vin_ids + tuple(obs.id for obs in record.observations if obs.name in incompatible)
                issues.append(LinkIssue("IDENTITY_DETAILS_CONFLICT", record.scope, ids, (asset.id,)))
                continue
            disputed = values.keys() & contradictions.get(vin, set())
            if disputed:
                ids = record.vin_ids + tuple(obs.id for obs in record.observations if obs.name in disputed)
                issues.append(LinkIssue("CROSS_DOCUMENT_CONFLICT", record.scope, ids, (asset.id,)))
                continue
            links.append(DocumentLink(asset.id, record.scope, record.vin_ids))
    status = ("PARTIAL" if links else "REVIEW") if issues else "LINKED"
    return LinkedDocument(item.document, status, tuple(links), item.observations, tuple(issues))


def link_vehicles(inventory: Manifest, extractions: Mapping[str, VehicleExtraction]) -> CaseLinkage:
    """Resolve exact links from evidence checked against a single case inventory."""
    inventory_ids = {source.id for source in inventory.source_files}
    if not extractions.keys() <= inventory_ids:
        raise ValueError("Extraction outside the selected case inventory")
    rejected = {key for issue in inventory.exceptions if issue.code == "ZIP_REJECTED" for key in issue.source_ids}
    sources = tuple(sorted(inventory.source_files, key=lambda source: (source.relative_path, source.id)))
    inputs = []
    for source in sources:
        if source.id in rejected:
            document = Document((source.id,), "UNKNOWN", _VERSION)
            inputs.append(_DocumentInput(document, issues=(LinkIssue("ZIP_REJECTED"),)))
        else:
            inputs.append(_read_document(source, extractions.get(source.id)))
    snapshot_complete = (
        not any(issue.code in _BLOCKING_INVENTORY for issue in inventory.exceptions)
        and not any(issue.code in _CHANGED_INPUT | {"EXTRACTION_UNAVAILABLE", "SOURCE_MISMATCH"}
                    for item in inputs for issue in item.issues)
    )
    case_issues = []
    if not snapshot_complete:
        case_issues.append("INVENTORY_INCOMPLETE")
    if not inputs:
        case_issues.append("NO_DOCUMENTS")
    details, blocked, roster = _anchors(tuple(inputs)) if snapshot_complete else ({}, set(), False)
    anchors = {vin: Asset(inventory.case_id, vin, "VEHICLE") for vin in sorted(details) if vin not in blocked}
    contradictions = _cross_document_conflicts(inputs, details, anchors)
    documents = tuple(
        _document_links(item, details, blocked, anchors, roster, snapshot_complete, contradictions)
        for item in inputs
    )
    by_asset = {}
    for document in documents:
        for link in document.links:
            by_asset.setdefault(link.asset_id, set()).add(document.document.id)
    assets = tuple(
        Asset(asset.case_id, asset.key, asset.kind, tuple(sorted(by_asset.get(asset.id, ()))))
        for asset in anchors.values()
    )
    review = bool(case_issues or inventory.exceptions or any(item.issues for item in documents))
    return CaseLinkage(
        inventory.case_id, inventory.id, "REVIEW" if review else "LINKED", sources, assets,
        documents, inventory.exceptions, tuple(case_issues),
    )
