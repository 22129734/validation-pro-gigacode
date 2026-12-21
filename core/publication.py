"""Publication results and confirmation boundary for a grouping plan."""

import json
from dataclasses import asdict, dataclass, field

from .grouping_plan import GroupingPlan


@dataclass(frozen=True)
class PublishEntry:
    source_id: str
    destination: str | None
    sha256: str | None
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class PublicationResult:
    plan_id: str
    case_id: str
    status: str
    package_path: str
    entries: tuple[PublishEntry, ...] = ()
    blockers: tuple[str, ...] = ()
    algorithm_version: str = field(init=False, default="publication/1")

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


def rejected_confirmation(plan: GroupingPlan, reason: str) -> PublicationResult:
    return PublicationResult(plan.id, plan.case_id, "REJECTED", plan.package_path, blockers=(reason,))
