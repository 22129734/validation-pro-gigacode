import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from enum import Enum

from ._manifest_json import decode_record, load_json


_SCHEMA_VERSION = 1
_SECTIONS = (
    "source_files", "documents", "evidence", "assets", "checks", "exceptions",
)

FieldValue = str | int | float | bool | None


def _stable_id(kind: str, *parts) -> str:
    identity = json.dumps(parts, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(identity.encode("ascii")).hexdigest()
    return f"{kind}_{digest}"


class EvidenceStatus(str, Enum):
    EXTRACTED = "EXTRACTED"
    CONFIRMED = "CONFIRMED"
    CONFLICT = "CONFLICT"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"
    UNREADABLE = "UNREADABLE"


class CheckStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"
    UNREADABLE = "UNREADABLE"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class SourceFile:
    case_id: str
    relative_path: str
    sha256: str
    media_type: str
    id: str = field(init=False)

    def __post_init__(self):
        path = self.relative_path.replace("\\", "/")
        if (
            ":" in path
            or "\0" in path
            or any(not part or part.endswith((".", " ")) for part in path.split("/"))
        ):
            raise ValueError("Source path must be relative to the case")
        digest = self.sha256.lower()
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Source SHA-256 must contain 64 hexadecimal characters")
        object.__setattr__(self, "relative_path", path)
        object.__setattr__(self, "sha256", digest)
        object.__setattr__(self, "id", _stable_id("source", self.case_id, path, digest))


@dataclass(frozen=True)
class PageRef:
    """Source of one document page. The order in Document.pages is the output order."""

    source_id: str
    page: int

    def __post_init__(self):
        if self.page < 1:
            raise ValueError("Source pages start at 1")


@dataclass(frozen=True)
class Document:
    source_ids: tuple[str, ...]
    kind: str
    algorithm_version: str
    pages: tuple[PageRef, ...] = ()
    id: str = field(init=False)

    def __post_init__(self):
        if not self.source_ids:
            raise ValueError("Document must have at least one source file")
        sources = tuple(sorted(set(self.source_ids)))
        _require_refs("Document page", (page.source_id for page in self.pages), set(sources))
        object.__setattr__(self, "source_ids", sources)
        object.__setattr__(self, "id", _stable_id(
            "document", sources, tuple((page.source_id, page.page) for page in self.pages),
        ))


@dataclass(frozen=True)
class Region:
    """Source rectangle in the coordinate system of its extractor."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self):
        if min(self.x, self.y) < 0 or min(self.width, self.height) <= 0:
            raise ValueError("Source region must have a nonnegative origin and positive size")


@dataclass(frozen=True)
class SourceLocation:
    source_id: str
    page: int | None = None
    sheet: str | None = None
    cell: str | None = None
    region: Region | None = None

    def __post_init__(self):
        if self.page is not None and self.page < 1:
            raise ValueError("Source pages start at 1")
        if self.cell is not None and not self.sheet:
            raise ValueError("A source cell must identify its sheet")


@dataclass(frozen=True)
class Evidence:
    document_id: str
    field_name: str
    location: SourceLocation
    method: str
    algorithm_version: str
    original: FieldValue = None
    normalized: FieldValue = None
    unit: str | None = None
    alternatives: tuple[FieldValue, ...] = ()
    status: EvidenceStatus = EvidenceStatus.UNKNOWN
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "status", EvidenceStatus(self.status))
        object.__setattr__(self, "id", _stable_id(
            "evidence", self.document_id, self.field_name, asdict(self.location),
            self.method, self.algorithm_version,
        ))


@dataclass(frozen=True)
class Asset:
    case_id: str
    key: str
    kind: str
    document_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "id", _stable_id("asset", self.case_id, self.key))


@dataclass(frozen=True)
class Check:
    case_id: str
    rule_id: str
    rule_version: str
    asset_id: str | None = None
    evidence_ids: tuple[str, ...] = ()
    status: CheckStatus = CheckStatus.UNKNOWN
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "status", CheckStatus(self.status))
        object.__setattr__(self, "id", _stable_id(
            "check", self.case_id, self.rule_id, self.rule_version, self.asset_id,
        ))


@dataclass(frozen=True)
class Exception:
    """A case issue for staff review."""

    case_id: str
    code: str
    key: str
    message: str
    source_ids: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()
    asset_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    check_ids: tuple[str, ...] = ()
    id: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "id", _stable_id("exception", self.case_id, self.code, self.key))


def _require_refs(label, ids, available):
    if any(item_id not in available for item_id in ids):
        raise ValueError(f"{label} references a record outside its scope")


@dataclass(frozen=True)
class Manifest:
    case_id: str
    algorithm_version: str
    source_files: tuple[SourceFile, ...] = ()
    documents: tuple[Document, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    assets: tuple[Asset, ...] = ()
    checks: tuple[Check, ...] = ()
    exceptions: tuple[Exception, ...] = ()
    schema_version: int = field(init=False, default=_SCHEMA_VERSION)
    id: str = field(init=False)

    def __post_init__(self):
        if not self.case_id or not self.algorithm_version:
            raise ValueError("Manifest requires a case ID and an algorithm version")
        indexes = {}
        for section in _SECTIONS:
            records = tuple(sorted(getattr(self, section), key=lambda record: record.id))
            indexes[section] = {record.id: record for record in records}
            if len(indexes[section]) != len(records):
                raise ValueError(f"Duplicate record ID in {section}")
            object.__setattr__(self, section, records)

        self._validate_links(indexes)
        snapshot = {name: [asdict(record) for record in getattr(self, name)] for name in _SECTIONS}
        object.__setattr__(self, "id", _stable_id(
            "manifest", self.schema_version, self.case_id, self.algorithm_version, snapshot,
        ))

    def _validate_links(self, indexes):
        for records in (self.source_files, self.assets, self.checks, self.exceptions):
            if any(record.case_id != self.case_id for record in records):
                raise ValueError("Manifest contains a record from another case")
        for document in self.documents:
            _require_refs("Document", document.source_ids, indexes["source_files"])
        page_sets = {document.id: set(document.pages) for document in self.documents if document.pages}
        for evidence in self.evidence:
            _require_refs("Evidence", (evidence.document_id,), indexes["documents"])
            document = indexes["documents"][evidence.document_id]
            location = evidence.location
            _require_refs("Evidence source", (location.source_id,), document.source_ids)
            if document.id in page_sets and location.page is not None:
                page = PageRef(location.source_id, location.page)
                _require_refs("Evidence page", (page,), page_sets[document.id])
        for asset in self.assets:
            _require_refs("Asset documents", asset.document_ids, indexes["documents"])
            _require_refs("Asset evidence", asset.evidence_ids, indexes["evidence"])
            linked = (indexes["evidence"][item].document_id for item in asset.evidence_ids)
            _require_refs("Asset evidence documents", linked, asset.document_ids)
        for check in self.checks:
            if check.asset_id is not None:
                _require_refs("Check asset", (check.asset_id,), indexes["assets"])
            _require_refs("Check evidence", check.evidence_ids, indexes["evidence"])
        for issue in self.exceptions:
            _require_refs("Exception sources", issue.source_ids, indexes["source_files"])
            _require_refs("Exception documents", issue.document_ids, indexes["documents"])
            _require_refs("Exception assets", issue.asset_ids, indexes["assets"])
            _require_refs("Exception evidence", issue.evidence_ids, indexes["evidence"])
            _require_refs("Exception checks", issue.check_ids, indexes["checks"])

    def to_json(self) -> str:
        """Return the versioned manifest, including record IDs and links."""
        return json.dumps(asdict(self), ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Manifest":
        data = load_json(text)
        version = data.get("schema_version")
        if type(version) is not int or version != _SCHEMA_VERSION:
            raise ValueError("Unsupported manifest schema version")
        return decode_record(cls, data, "manifest")
