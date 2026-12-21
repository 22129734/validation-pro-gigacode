"""Records shared by document parsers and their JSON output."""

import json
from dataclasses import asdict, dataclass, field

from .models import SourceFile, SourceLocation


@dataclass(frozen=True)
class ParsedUnit:
    location: SourceLocation
    text: str
    line: int | None = None
    row: int | None = None
    column: int | None = None
    xml_path: tuple[str, ...] = ()
    attribute: str | None = None
    segment: int | None = None


@dataclass(frozen=True)
class ParseIssue:
    code: str
    message: str
    location: SourceLocation | None = None


@dataclass(frozen=True)
class ParsedSource:
    source: SourceFile | None
    status: str
    parser_version: str | None = None
    units: tuple[ParsedUnit, ...] = ()
    issues: tuple[ParseIssue, ...] = ()
    schema_version: int = field(init=False, default=1)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)
